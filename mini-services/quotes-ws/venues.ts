/**
 * Live exchange WebSocket streams → in-memory L2 order books.
 * Public market data only — no API keys anywhere.
 *
 * Mirrors scripts/market/ws_books.py (upstream Python bot):
 *   - delta venues (bybit/binance/aster/okx/bitget) keep a local book from a
 *     REST snapshot + deltas with strict sequence continuity; a gap hides the
 *     book until a fresh snapshot chains again
 *   - binance/aster buffer events while unsynced and replay them after the
 *     next snapshot (the documented binance algorithm)
 *   - hyperliquid pushes a full book on every message
 *   - an instrument that keeps killing the connection is culled to REST
 */
"use strict";

export type Level = [number, number]; // [price, baseQty]
export type BookSide = Level[];

export interface LiveBook {
  bids: BookSide;
  asks: BookSide;
  tsMs: number; // local recv time of the last update
  msgs: number;
  resyncs: number;
}

export type VenueId = "aster" | "bybit" | "binance" | "bitget" | "okx" | "hyperliquid";

export const WS_VENUES: VenueId[] = ["aster", "bybit", "binance", "bitget", "okx", "hyperliquid"];

const WS_URLS: Record<VenueId, string> = {
  bybit: "wss://stream.bybit.com/v5/public/linear",
  binance: "wss://fstream.binance.com/stream",
  aster: "wss://fstream.asterdex.com/stream",
  okx: "wss://ws.okx.com/ws/v5/public",
  bitget: "wss://ws.bitget.com/v2/ws/public",
  hyperliquid: "wss://api.hyperliquid.xyz/ws",
};

const KEEPALIVE_SEC: Partial<Record<VenueId, number>> = {
  bybit: 18, okx: 25, bitget: 25, hyperliquid: 45,
};

const STRICT_CHAIN: Partial<Record<VenueId, boolean>> = { binance: true };
const RELAXED_RESEED_MS = 60_000;
const BUF_CAP = 300;
const LEVELS_KEEP = 60; // local book depth kept per side

const RESYNC_MIN_INTERVAL_MS = 2_000;

function num(x: unknown): number {
  const v = typeof x === "number" ? x : parseFloat(String(x));
  return Number.isFinite(v) ? v : 0;
}

function levels(raw: unknown, qtyMult = 1): Level[] {
  const out: Level[] = [];
  if (!Array.isArray(raw)) return out;
  for (const lvl of raw) {
    if (!Array.isArray(lvl) || lvl.length < 2) continue;
    const px = num(lvl[0]);
    const qty = num(lvl[1]) * qtyMult;
    if (px > 0 && qty >= 0) out.push([px, qty]);
  }
  return out;
}

/** One symbol's L2 book maintained from snapshot + delta messages. */
class BookState {
  bids = new Map<number, number>();
  asks = new Map<number, number>();
  synced = false;
  gap = false;
  lastMsgMs = 0;
  msgs = 0;
  resyncs = 0;
  seedId = 0;
  prevU = 0;
  seededMs = 0;
  okxSeq = 0;
  bitgetSeq = 0;
  bybitU = 0;
  buf: Array<{ U: number; u: number; pu: number; bids: Level[]; asks: Level[] }> = [];
  private lastResyncMs = 0;
  private resyncFailures = 0;

  applySnapshot(bids: Level[], asks: Level[]) {
    this.bids = new Map(bids.filter(([px, q]) => px > 0 && q > 0));
    this.asks = new Map(asks.filter(([px, q]) => px > 0 && q > 0));
    this.synced = true;
    this.gap = false;
  }

  applyDelta(bids: Level[], asks: Level[]) {
    for (const [px, q] of bids) {
      if (q > 0) this.bids.set(px, q);
      else this.bids.delete(px);
    }
    for (const [px, q] of asks) {
      if (q > 0) this.asks.set(px, q);
      else this.asks.delete(px);
    }
  }

  /** True when a REST re-snapshot is allowed now (adaptive backoff 2s → 30s). */
  noteResync(): boolean {
    const now = Date.now();
    const interval = Math.min(RESYNC_MIN_INTERVAL_MS * 2 ** this.resyncFailures, 30_000);
    if (now - this.lastResyncMs < interval) return false;
    this.lastResyncMs = now;
    this.resyncFailures += 1;
    this.resyncs += 1;
    return true;
  }

  resetResync() {
    this.resyncFailures = 0;
  }

  touch() {
    this.lastMsgMs = Date.now();
    this.msgs += 1;
  }

  toBook(): LiveBook | null {
    if (!this.synced || !this.bids.size || !this.asks.size) return null;
    return {
      bids: [...this.bids.entries()].sort((a, b) => b[0] - a[0]).slice(0, LEVELS_KEEP),
      asks: [...this.asks.entries()].sort((a, b) => a[0] - b[0]).slice(0, LEVELS_KEEP),
      tsMs: this.lastMsgMs,
      msgs: this.msgs,
      resyncs: this.resyncs,
    };
  }

  reset() {
    this.synced = false;
    this.gap = false;
    this.seedId = 0;
    this.prevU = 0;
    this.seededMs = 0;
    this.okxSeq = 0;
    this.bitgetSeq = 0;
    this.bybitU = 0;
  }
}

// ── OKX contract size (ctVal) cache ─────────────────────────────────────────
const okxCtVal = new Map<string, number>();
let okxCtValFetched = new Map<string, Promise<number>>();

async function fetchOkxCtVal(instId: string): Promise<number> {
  const hit = okxCtVal.get(instId);
  if (hit) return hit;
  const pending = okxCtValFetched.get(instId);
  if (pending) return pending;
  const p = (async () => {
    try {
      const res = await fetch(
        `https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId=${instId}`,
        { signal: AbortSignal.timeout(7000) },
      );
      const j = (await res.json()) as { data?: Array<{ ctVal?: string }> };
      const v = num(j?.data?.[0]?.ctVal) || 0;
      if (v > 0) okxCtVal.set(instId, v);
      return v;
    } catch {
      return 0;
    } finally {
      okxCtValFetched.delete(instId);
    }
  })();
  okxCtValFetched.set(instId, p);
  return p;
}

export interface VenueStatus {
  connected: boolean;
  status: string;
  connects: number;
  lastError: string;
  bases: Record<string, { synced: boolean; ageMs: number | null; msgs: number; disabled: boolean }>;
}

/** One WS connection per venue serving every subscribed symbol. */
export class VenueStream {
  readonly venue: VenueId;
  readonly quote: string;
  private bases = new Set<string>();
  private states = new Map<string, BookState>();
  private disabled = new Set<string>();
  private baseFailures = new Map<string, number>();
  private ws: WebSocket | null = null;
  private status = "stopped";
  private connects = 0;
  private lastError = "";
  private stopped = false;
  private needsReconnect = false;
  private connStarted = 0;
  private msgsAtStart = new Map<string, number>();
  private lastKeepalive = 0;
  private backoffMs = 1_000;
  private loopPromise: Promise<void> | null = null;

  constructor(venue: VenueId, quote = "USDT") {
    this.venue = venue;
    this.quote = quote.toUpperCase();
  }

  symbol(base: string): string {
    return `${base}${this.quote}`;
  }

  activeBases(): string[] {
    return [...this.bases].filter((b) => !this.disabled.has(b)).sort();
  }

  addBases(bases: Iterable<string>): void {
    let added = false;
    for (const b of bases) {
      const base = b.toUpperCase();
      // Re-requested (engine tick / browser subscribe) → give a culled symbol
      // a fresh chance: a transient outage must not disable it forever.
      this.disabled.delete(base);
      this.baseFailures.delete(base);
      if (this.bases.has(base)) continue;
      this.bases.add(base);
      this.states.set(base, new BookState());
      added = true;
    }
    if (added && this.loopPromise) {
      if (this.venue === "binance" || this.venue === "aster") {
        // streams are baked into the connect URL → reconnect with the new set
        // (loopPromise, not this.ws: a symbol added DURING the handshake must
        // also trigger a reconnect, otherwise the socket opens without it)
        this.needsReconnect = true;
        try {
          this.ws?.close();
        } catch { /* ignore */ }
      } else if (this.ws) {
        const fresh = [...bases].map((b) => b.toUpperCase())
          .filter((b) => this.bases.has(b) && !this.disabled.has(b));
        for (const msg of this.subMessages(fresh)) {
          try {
            this.ws.send(msg);
          } catch { /* reconnect will resubscribe */ }
        }
      }
    }
  }

  removeBases(bases: Iterable<string>): void {
    for (const b of bases) {
      const base = b.toUpperCase();
      this.bases.delete(base);
      this.states.delete(base);
      this.disabled.delete(base);
      this.baseFailures.delete(base);
    }
  }

  hasBases(): boolean {
    return this.bases.size > 0;
  }

  start(): void {
    if (this.loopPromise) return;
    this.stopped = false;
    this.loopPromise = this.runLoop();
  }

  stop(): void {
    this.stopped = true;
    this.needsReconnect = true;
    try {
      this.ws?.close();
    } catch { /* ignore */ }
  }

  getBook(base: string, maxStaleMs = 10_000): LiveBook | null {
    const st = this.states.get(base.toUpperCase());
    if (!st || this.disabled.has(base.toUpperCase())) return null;
    if (!st.synced) return null;
    if (!st.lastMsgMs || Date.now() - st.lastMsgMs > maxStaleMs) return null;
    return st.toBook();
  }

  status2(): VenueStatus {
    const now = Date.now();
    const bases: VenueStatus["bases"] = {};
    for (const [b, st] of this.states) {
      bases[b] = {
        synced: st.synced,
        ageMs: st.lastMsgMs ? now - st.lastMsgMs : null,
        msgs: st.msgs,
        disabled: this.disabled.has(b),
      };
    }
    return {
      connected: this.status === "live",
      status: this.status,
      connects: this.connects,
      lastError: this.lastError,
      bases,
    };
  }

  // ── subscription payloads ────────────────────────────────────────────────
  private subMessages(bases: string[]): string[] {
    const sym = (b: string) => this.symbol(b);
    switch (this.venue) {
      case "bybit":
        return bases.length
          ? [JSON.stringify({ op: "subscribe", args: bases.map((b) => `orderbook.50.${sym(b)}`) })]
          : [];
      case "okx":
        return bases.length
          ? [JSON.stringify({ op: "subscribe", args: bases.map((b) => ({ channel: "books", instId: `${b}-${this.quote}-SWAP` })) })]
          : [];
      case "bitget":
        return bases.length
          ? [JSON.stringify({ op: "subscribe", args: bases.map((b) => ({ instType: `${this.quote}-FUTURES`, channel: "books", instId: sym(b) })) })]
          : [];
      case "hyperliquid":
        return bases.map((b) => JSON.stringify({ method: "subscribe", subscription: { type: "l2Book", coin: b } }));
      case "binance":
      case "aster":
        return []; // streams are baked into the connect URL
    }
  }

  private keepaliveMsg(): string {
    switch (this.venue) {
      case "bybit": return JSON.stringify({ op: "ping" });
      case "hyperliquid": return JSON.stringify({ method: "ping" });
      case "okx":
      case "bitget": return "ping";
      default: return "";
    }
  }

  private connectUrl(): string {
    if (this.venue === "binance" || this.venue === "aster") {
      const streams = this.activeBases().map((b) => `${encodeURIComponent(this.symbol(b).toLowerCase())}@depth@100ms`).join("/");
      if (!streams) throw new Error(`${this.venue}: no active symbols`);
      return `${WS_URLS[this.venue]}?streams=${streams}`;
    }
    return WS_URLS[this.venue];
  }

  // ── REST snapshot for delta venues (binance/aster) ───────────────────────
  private async restSnapshot(base: string): Promise<{ bids: Level[]; asks: Level[]; seedId: number } | null> {
    if (this.venue !== "binance" && this.venue !== "aster") return null;
    const host = this.venue === "binance" ? "fapi.binance.com" : "fapi.asterdex.com";
    const res = await fetch(
      `https://${host}/fapi/v1/depth?symbol=${this.symbol(base)}&limit=50`,
      { signal: AbortSignal.timeout(9000) },
    );
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const d = (await res.json()) as { bids?: unknown; asks?: unknown; lastUpdateId?: number };
    return { bids: levels(d.bids), asks: levels(d.asks), seedId: num(d.lastUpdateId) };
  }

  // ── message parsing ──────────────────────────────────────────────────────
  private handleMessage(payload: string): void {
    let msg: any;
    try {
      msg = JSON.parse(payload);
    } catch {
      return;
    }
    if (!msg || typeof msg !== "object") return;
    switch (this.venue) {
      case "bybit": this.onBybit(msg); break;
      case "binance":
      case "aster": this.onBinance(typeof msg.data === "object" && msg.data ? msg.data : msg); break;
      case "okx": this.onOkx(msg); break;
      case "bitget": this.onBitget(msg); break;
      case "hyperliquid": this.onHyperliquid(msg); break;
    }
  }

  private baseFromSymbol(sym: string): string {
    const s = String(sym).toUpperCase();
    return s.endsWith(this.quote) && s.length > this.quote.length ? s.slice(0, -this.quote.length) : s;
  }

  private onBybit(msg: any) {
    if (!String(msg?.topic ?? "").startsWith("orderbook.")) return;
    const data = msg.data ?? {};
    const base = this.baseFromSymbol(data.s ?? "");
    const st = this.states.get(base);
    if (!st) return;
    st.touch();
    const bids = levels(data.b);
    const asks = levels(data.a);
    const kind = msg.type;
    if (kind === "snapshot") {
      st.applySnapshot(bids, asks);
      st.bybitU = num(data.u);
      return;
    }
    if (kind !== "delta") return;
    const u = num(data.u);
    if (!st.bybitU) return; // delta before the snapshot
    if (u !== st.bybitU + 1) {
      st.synced = false;
      st.gap = true; // reconnect re-snapshots
      return;
    }
    st.applyDelta(bids, asks);
    st.bybitU = u;
  }

  /** Chain one depthUpdate onto a seeded book (binance/aster). */
  private binanceEvent(
    st: BookState,
    evU: number, evu: number, evpu: number,
    bids: Level[], asks: Level[],
  ) {
    if (!st.prevU) {
      if (st.seedId && evU <= st.seedId + 1 && st.seedId + 1 <= evu) {
        st.applyDelta(bids, asks);
        st.prevU = evu;
        st.resetResync();
      } else if (evu && evu <= st.seedId) {
        // predates the snapshot → drain
      } else if (STRICT_CHAIN[this.venue]) {
        st.synced = false; // changes lost → hide + reseed
      } else {
        // relaxed (aster): REST id space lags the WS feed → first newer event
        // becomes the chain head without applying its delta
        st.prevU = evu;
        st.resetResync();
      }
      return;
    }
    if (evpu === st.prevU) {
      st.applyDelta(bids, asks);
      st.prevU = evu;
      st.resetResync();
    } else if (!STRICT_CHAIN[this.venue] && Date.now() - st.seededMs >= RELAXED_RESEED_MS) {
      st.synced = false; // relaxed: periodic reseed heals drift
    } else {
      st.prevU = 0;
      st.synced = false; // chain broken → hide + reseed
    }
  }

  private onBinance(data: any) {
    if (!data || data.e !== "depthUpdate") return;
    const base = this.baseFromSymbol(data.s ?? "");
    const st = this.states.get(base);
    if (!st) return;
    st.touch();
    const bids = levels(data.b);
    const asks = levels(data.a);
    const evU = num(data.U);
    const evu = num(data.u);
    const evpu = num(data.pu);
    if (!st.synced) {
      st.buf.push({ U: evU, u: evu, pu: evpu, bids, asks });
      if (st.buf.length > BUF_CAP) st.buf.splice(0, st.buf.length - BUF_CAP);
      if (!st.noteResync()) return;
      this.restSnapshot(base)
        .then((snap) => {
          if (!snap || !snap.seedId || !this.states.has(base)) return;
          st.applySnapshot(snap.bids, snap.asks);
          st.seedId = snap.seedId;
          st.prevU = 0;
          st.seededMs = Date.now();
          st.synced = true;
          const buf = st.buf;
          st.buf = [];
          for (const ev of buf) {
            if (ev.u <= st.seedId) continue;
            this.binanceEvent(st, ev.U, ev.u, ev.pu, ev.bids, ev.asks);
            if (!st.synced) break;
          }
        })
        .catch((e) => {
          this.lastError = `snapshot ${base}: ${e instanceof Error ? e.message : String(e)}`;
        });
      return;
    }
    this.binanceEvent(st, evU, evu, evpu, bids, asks);
  }

  private onOkx(msg: any) {
    const arg = msg?.arg ?? {};
    if (String(arg.channel ?? "") !== "books") return;
    const inst = String(arg.instId ?? "");
    const base = inst.split("-")[0].toUpperCase();
    const st = this.states.get(base);
    if (!st) return;
    const rows = msg.data ?? [];
    if (!rows.length) return;
    const row = rows[0];
    const ctVal = okxCtVal.get(inst) ?? 0;
    if (ctVal <= 0) {
      // scale unknown → fetch once, book stays hidden until it arrives
      void fetchOkxCtVal(inst);
      return;
    }
    st.touch();
    const bids = levels(row.bids, ctVal);
    const asks = levels(row.asks, ctVal);
    const seq = num(row.seqId);
    const action = msg.action;
    if (action === "snapshot") {
      st.applySnapshot(bids, asks);
      st.okxSeq = seq;
      return;
    }
    if (action !== "update") return;
    if (!st.okxSeq) return; // update before the snapshot
    const prevSeq = num(row.prevSeqId);
    const ok = prevSeq ? prevSeq === st.okxSeq : seq === st.okxSeq + 1;
    if (!ok) {
      st.synced = false;
      st.gap = true;
      return;
    }
    st.applyDelta(bids, asks);
    st.okxSeq = seq;
  }

  private onBitget(msg: any) {
    const arg = msg?.arg ?? {};
    if (String(arg.channel ?? "") !== "books") return;
    const base = this.baseFromSymbol(String(arg.instId ?? ""));
    const st = this.states.get(base);
    if (!st) return;
    const rows = msg.data ?? [];
    if (!rows.length) return;
    const row = rows[0];
    st.touch();
    const bids = levels(row.bids);
    const asks = levels(row.asks);
    const action = msg.action;
    if (action === "snapshot") {
      st.applySnapshot(bids, asks);
      st.bitgetSeq = num(row.seqId);
      return;
    }
    if (action !== "update") return;
    const seq = num(row.seqId);
    const prev = num(row.prevSeqId);
    if (!st.bitgetSeq) return;
    const ok = prev ? prev === st.bitgetSeq && seq === prev + 1 : seq === st.bitgetSeq + 1;
    if (!ok) {
      st.synced = false;
      st.gap = true;
      return;
    }
    st.applyDelta(bids, asks);
    if (seq) st.bitgetSeq = seq;
  }

  private onHyperliquid(msg: any) {
    if (String(msg?.channel ?? "") !== "l2Book") return;
    const data = msg.data ?? {};
    const base = String(data.coin ?? "").toUpperCase();
    const st = this.states.get(base);
    if (!st) return;
    st.touch();
    const conv = (rows: unknown): Level[] => {
      const out: Level[] = [];
      if (!Array.isArray(rows)) return out;
      for (const r of rows) {
        const px = num((r as any)?.px);
        const sz = num((r as any)?.sz);
        if (px > 0 && sz >= 0) out.push([px, sz]);
      }
      return out;
    };
    const lv = data.levels ?? [];
    st.applySnapshot(conv(lv[0]), conv(lv[1]));
  }

  // ── connection lifecycle ─────────────────────────────────────────────────
  private needsResync(): boolean {
    for (const st of this.states.values()) if (st.gap) return true;
    return false;
  }

  /** Cull symbols that keep killing the connection (invalid instrument). */
  private onDisconnect(): void {
    const lifetime = Date.now() - this.connStarted;
    for (const b of this.activeBases()) {
      const st = this.states.get(b);
      if (!st) continue;
      if (st.msgs > (this.msgsAtStart.get(b) ?? 0) || lifetime >= 5_000) {
        this.baseFailures.set(b, 0);
        continue;
      }
      const fails = (this.baseFailures.get(b) ?? 0) + 1;
      this.baseFailures.set(b, fails);
      if (fails >= 3) {
        this.disabled.add(b);
        console.error(`[quotes-ws] ${this.venue}: ${b} culled to REST fallback`);
      }
    }
  }

  private async runLoop(): Promise<void> {
    const ka = KEEPALIVE_SEC[this.venue] ?? 0;
    while (!this.stopped) {
      try {
        this.status = "connecting";
        const url = this.connectUrl();
        await this.connect(url);
        this.connects += 1;
        this.backoffMs = 1_000;
        for (const st of this.states.values()) st.reset();
        this.connStarted = Date.now();
        this.lastKeepalive = this.connStarted;
        this.msgsAtStart = new Map([...this.states].map(([b, st]) => [b, st.msgs]));
        for (const text of this.subMessages(this.activeBases())) {
          this.ws?.send(text);
        }
        this.status = "live";
        await this.pump(ka);
        this.needsReconnect = false; // consumed → next iteration rebuilds the URL
      } catch (e) {
        if (!this.stopped) this.lastError = e instanceof Error ? e.message : String(e);
      } finally {
        this.onDisconnect();
        try {
          this.ws?.close();
        } catch { /* ignore */ }
        this.ws = null;
      }
      if (this.stopped || !this.hasBases()) break;
      this.status = "backoff";
      await sleep(Math.min(this.backoffMs, 30_000));
      this.backoffMs = Math.round(this.backoffMs * 1.7);
    }
    this.status = this.stopped ? "stopped" : "idle";
    this.loopPromise = null;
  }

  private connect(url: string): Promise<void> {
    return new Promise((resolve, reject) => {
      let settled = false;
      const ws = new WebSocket(url);
      const timer = setTimeout(() => {
        if (settled) return;
        settled = true;
        try { ws.close(); } catch { /* ignore */ }
        reject(new Error("open timeout"));
      }, 10_000);
      ws.onopen = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        this.ws = ws;
        resolve();
      };
      ws.onerror = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(new Error("ws error"));
      };
      ws.onclose = () => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        reject(new Error("closed before open"));
      };
      // once connected, pump() takes over message handling
      ws.onmessage = (ev) => {
        if (typeof ev.data === "string") this.handleMessage(ev.data);
      };
    });
  }

  private pump(keepaliveSec: number): Promise<void> {
    return new Promise((resolve) => {
      const ws = this.ws;
      if (!ws) return resolve();
      const prevOnMessage = ws.onmessage;
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearInterval(timer);
        resolve();
      };
      const timer = setInterval(() => {
        if (this.stopped || this.needsReconnect || this.ws !== ws) return finish();
        const now = Date.now();
        if (keepaliveSec && now - this.lastKeepalive > keepaliveSec * 1000) {
          const kmsg = this.keepaliveMsg();
          if (kmsg) {
            try { ws.send(kmsg); } catch { return finish(); }
          }
          this.lastKeepalive = now;
        }
        if (this.needsResync() && (this.venue === "bybit" || this.venue === "okx" || this.venue === "bitget")) {
          finish(); // reconnect → server sends a fresh snapshot
        }
      }, 250);
      ws.onclose = () => finish();
      ws.onmessage = (ev) => {
        if (typeof ev.data === "string") this.handleMessage(ev.data);
        void prevOnMessage;
      };
      ws.onerror = () => finish();
    });
  }
}

function sleep(ms: number): Promise<void> {
  return new Promise((r) => setTimeout(r, ms));
}
