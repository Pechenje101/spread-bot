/**
 * quotes-ws — live order-book hub for the web terminal.
 *
 * Connects to public exchange WebSocket streams (no API keys), maintains L2
 * books in memory and serves them to:
 *   1. the browser  — socket.io (book events ~4 Hz per venue+symbol, status)
 *   2. the Next.js engine — plain HTTP GET /books (WS-fresh books for tick())
 *
 * The web strategy logic degrades to REST automatically whenever a book is
 * missing/stale here, so this service is an accelerator, not a dependency.
 */
"use strict";

import { createServer } from "http";
import { Server } from "socket.io";
import { VenueStream, WS_VENUES, type LiveBook, type VenueId } from "./venues";

const PORT = Number(process.env.PORT || 3030); // socket.io (browser via Caddy)
const HTTP_PORT = Number(process.env.HTTP_PORT || 3031); // plain HTTP (Next.js engine)
const EMIT_INTERVAL_MS = 250; // ~4 Hz per venue+symbol
const HTTP_MAX_AGE_MS = 5_000; // /books serves only fresher books
const TOP_LEVELS = 50; // payload cap per side (parity with REST limit=50)

// ── stream manager (refcounted subscriptions) ───────────────────────────────

const streams = new Map<VenueId, VenueStream>();
const refCounts = new Map<string, number>(); // "venue|base" → subscribers

/** One shared normalizer for subscribe/unsubscribe/HTTP — a mismatch here
 * leaks refcounts and keeps dead streams alive (review §7.3: ERAUSDT vs ERA). */
function normalizeBase(raw: string): string {
  return String(raw).toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim();
}

function streamFor(venue: VenueId): VenueStream | null {
  if (!WS_VENUES.includes(venue)) return null;
  let s = streams.get(venue);
  if (!s) {
    s = new VenueStream(venue, "USDT");
    streams.set(venue, s);
  }
  return s;
}

function subscribe(venues: string[], bases: string[]): void {
  for (const vRaw of venues) {
    const v = String(vRaw).toLowerCase() as VenueId;
    const s = streamFor(v);
    if (!s) continue;
    const fresh: string[] = [];
    for (const bRaw of bases) {
      const base = normalizeBase(bRaw);
      if (!/^[A-Z0-9]{1,12}$/.test(base)) continue;
      const key = `${v}|${base}`;
      refCounts.set(key, (refCounts.get(key) ?? 0) + 1);
      fresh.push(base);
    }
    if (fresh.length) {
      s.addBases(fresh);
      s.start();
    }
  }
}

function unsubscribe(venues: string[], bases: string[]): void {
  for (const vRaw of venues) {
    const v = String(vRaw).toLowerCase() as VenueId;
    const s = streams.get(v);
    for (const bRaw of bases) {
      const base = normalizeBase(bRaw);
      const key = `${v}|${base}`;
      const n = (refCounts.get(key) ?? 0) - 1;
      if (n > 0) {
        refCounts.set(key, n);
        continue;
      }
      refCounts.delete(key);
      s?.removeBases([base]);
    }
  }
}

/** Server-side interest (engine ticks): keep streams running without a ref. */
function ensureStreams(venues: string[], bases: string[]): void {
  for (const vRaw of venues) {
    const v = String(vRaw).toLowerCase() as VenueId;
    const s = streamFor(v);
    if (!s) continue;
    const fresh: string[] = [];
    for (const bRaw of bases) {
      const base = normalizeBase(bRaw);
      if (!/^[A-Z0-9]{1,12}$/.test(base)) continue;
      fresh.push(base);
    }
    if (fresh.length) {
      s.addBases(fresh);
      s.start();
    }
  }
}

// ── socket.io ────────────────────────────────────────────────────────────────

// ── HTTP API for the Next.js engine (server-to-server, no gateway) ─────────
// Lives on its own port: socket.io with path "/" owns every request on PORT.

const httpApi = createServer((req, res) => {
  const url = new URL(req.url ?? "/", "http://localhost");
  if (url.pathname === "/health") {
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true, ts: Date.now() }));
    return;
  }
  if (url.pathname === "/books") {
    // Request caps (review §7.2): the engine needs a handful of books, not
    // an unbounded scan. Oversized requests are refused cheaply.
    const venues = (url.searchParams.get("venues") ?? "").split(",").filter(Boolean);
    const bases = (url.searchParams.get("bases") ?? "").split(",").filter(Boolean);
    if (venues.length > 8 || bases.length > 64) {
      res.writeHead(400, { "content-type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: "too many venues/bases (max 8x64)" }));
      return;
    }
    if (url.searchParams.get("ensure") === "1") ensureStreams(venues, bases);
    const books: Record<string, LiveBook | null> = {};
    for (const vRaw of venues) {
      const v = vRaw.toLowerCase() as VenueId;
      const s = streams.get(v);
      for (const bRaw of bases) {
        const base = normalizeBase(bRaw);
        const book = s?.getBook(base, HTTP_MAX_AGE_MS) ?? null;
        if (book) {
          books[`${v}|${base}`] = {
            bids: book.bids.slice(0, TOP_LEVELS),
            asks: book.asks.slice(0, TOP_LEVELS),
            tsMs: book.tsMs,
            msgs: book.msgs,
            resyncs: book.resyncs,
          };
        } else {
          books[`${v}|${base}`] = null;
        }
      }
    }
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true, ts: Date.now(), books }));
    return;
  }
  res.writeHead(404, { "content-type": "application/json" });
  res.end(JSON.stringify({ ok: false, error: "not found" }));
});

// socket.io face on PORT (browser via Caddy): path "/" owns every request
const wsServer = createServer();
const io = new Server(wsServer, {
  // DO NOT change the path — Caddy forwards /?XTransformPort=3030 here
  path: "/",
  cors: { origin: "*", methods: ["GET", "POST"] },
  pingTimeout: 60_000,
  pingInterval: 25_000,
});

io.on("connection", (socket) => {
  const connRefs: Array<{ venues: string[]; bases: string[] }> = [];

  socket.on("subscribe", (data: { venues?: string[]; bases?: string[] }) => {
    const venues = Array.isArray(data?.venues) ? data.venues.map(String) : [];
    const bases = Array.isArray(data?.bases) ? data.bases.map(String) : [];
    if (!venues.length || !bases.length) return;
    connRefs.push({ venues, bases });
    subscribe(venues, bases);
    // give the new subscriber an immediate snapshot of what we already have
    const books: Record<string, LiveBook | null> = {};
    for (const v of venues) {
      const s = streams.get(v.toLowerCase() as VenueId);
      for (const b of bases) {
        books[`${v}|${b.toUpperCase()}`] = s?.getBook(b, 60_000) ?? null;
      }
    }
    socket.emit("books", { books, ts: Date.now() });
    socket.emit("status", { venues: statusSnapshot(), ts: Date.now() });
  });

  socket.on("unsubscribe", (data: { venues?: string[]; bases?: string[] }) => {
    const venues = Array.isArray(data?.venues) ? data.venues.map(String) : [];
    const bases = Array.isArray(data?.bases) ? data.bases.map(String) : [];
    unsubscribe(venues, bases);
  });

  socket.on("disconnect", () => {
    for (const r of connRefs) unsubscribe(r.venues, r.bases);
  });
});

function statusSnapshot(): Record<string, ReturnType<VenueStream["status2"]>> {
  const out: Record<string, ReturnType<VenueStream["status2"]>> = {};
  for (const [v, s] of streams) out[v] = s.status2();
  return out;
}

// ── periodic emits ───────────────────────────────────────────────────────────

let lastEmitMs = 0;

setInterval(() => {
  const now = Date.now();
  const books: Record<string, LiveBook | null> = {};
  let any = false;
  for (const [v, s] of streams) {
    for (const base of s.activeBases()) {
      const key = `${v}|${base}`;
      if (!refCounts.has(key)) continue; // nobody listens
      const book = s.getBook(base, 10_000);
      if (book && book.tsMs > lastEmitMs) {
        books[key] = {
          bids: book.bids.slice(0, TOP_LEVELS),
          asks: book.asks.slice(0, TOP_LEVELS),
          tsMs: book.tsMs,
          msgs: book.msgs,
          resyncs: book.resyncs,
        };
        any = true;
      }
    }
  }
  lastEmitMs = now;
  if (any) io.emit("books", { books, ts: now });
}, EMIT_INTERVAL_MS);

setInterval(() => {
  io.emit("status", { venues: statusSnapshot(), ts: Date.now() });
}, 3_000);

httpApi.listen(HTTP_PORT, "127.0.0.1", () => {
  // Loopback bind (review §7.2): the HTTP face is server-to-server (the
  // Next.js engine on the same host) and must never be exposed directly.
  console.log(`[quotes-ws] HTTP books api on 127.0.0.1:${HTTP_PORT} (/books, /health)`);
});

wsServer.listen(PORT, () => {
  console.log(`[quotes-ws] socket.io on :${PORT} path "/" (venues: ${WS_VENUES.join(", ")})`);
});

process.on("SIGTERM", () => process.exit(0));
process.on("SIGINT", () => process.exit(0));
