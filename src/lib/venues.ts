/**
 * Venue adapters — public order-book fetchers for futures/perps.
 * Unified output: bids sorted descending, asks ascending, [price, qtyBase].
 * Qty is ALWAYS normalized to base units (OKX needs ctVal conversion).
 */

export type Level = [number, number]; // [price, baseQty]
export type Book = { bids: Level[]; asks: Level[] };

export type VenueId = "aster" | "bybit" | "binance" | "bitget" | "okx" | "hyperliquid";

export interface VenueMeta {
  id: VenueId;
  name: string;
  defaultFeePct: number; // taker, % per side
  quote: "USDT" | "USDC";
}

export const VENUES: Record<VenueId, VenueMeta> = {
  aster: { id: "aster", name: "AsterDex", defaultFeePct: 0.04, quote: "USDT" },
  bybit: { id: "bybit", name: "Bybit", defaultFeePct: 0.055, quote: "USDT" },
  binance: { id: "binance", name: "Binance", defaultFeePct: 0.05, quote: "USDT" },
  bitget: { id: "bitget", name: "Bitget", defaultFeePct: 0.06, quote: "USDT" },
  okx: { id: "okx", name: "OKX", defaultFeePct: 0.05, quote: "USDT" },
  hyperliquid: { id: "hyperliquid", name: "Hyperliquid", defaultFeePct: 0.045, quote: "USDC" },
};

export const VENUE_IDS = Object.keys(VENUES) as VenueId[];

const TIMEOUT_MS = 7000;

function num(x: unknown): number {
  const v = typeof x === "number" ? x : parseFloat(String(x));
  return Number.isFinite(v) ? v : 0;
}

function normalizeLevels(raw: unknown, scaleQty = 1): Level[] {
  if (!Array.isArray(raw)) return [];
  const out: Level[] = [];
  for (const row of raw) {
    if (!Array.isArray(row) || row.length < 2) continue;
    const p = num(row[0]);
    const q = num(row[1]) * scaleQty;
    if (p > 0 && q > 0) out.push([p, q]);
  }
  return out;
}

async function fetchJson(url: string, init?: RequestInit): Promise<unknown> {
  const res = await fetch(url, {
    ...init,
    signal: AbortSignal.timeout(TIMEOUT_MS),
    cache: "no-store",
    headers: { accept: "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

// ── OKX: qty comes in contracts → need ctVal from instruments (cached 1h) ──
const okxCtValCache = new Map<string, { ctVal: number; ts: number }>();

async function okxCtVal(instId: string): Promise<number> {
  const hit = okxCtValCache.get(instId);
  if (hit && Date.now() - hit.ts < 3_600_000) return hit.ctVal;
  const j = (await fetchJson(
    `https://www.okx.com/api/v5/public/instruments?instType=SWAP&instId=${instId}`
  )) as { data?: Array<{ ctVal?: string }> };
  const ctVal = num(j?.data?.[0]?.ctVal) || 1;
  okxCtValCache.set(instId, { ctVal, ts: Date.now() });
  return ctVal;
}

export async function fetchBook(venue: VenueId, base: string): Promise<Book> {
  const sym = base.toUpperCase().replace(/USDT$|USDC$|PERP$/, "");
  let rawBids: unknown;
  let rawAsks: unknown;
  let qtyScale = 1;

  switch (venue) {
    case "bybit": {
      const j = (await fetchJson(
        `https://api.bybit.com/v5/market/orderbook?category=linear&symbol=${sym}USDT&limit=50`
      )) as { result?: { b?: unknown; a?: unknown } };
      rawBids = j?.result?.b;
      rawAsks = j?.result?.a;
      break;
    }
    case "aster": {
      const j = (await fetchJson(
        `https://fapi.asterdex.com/fapi/v1/depth?symbol=${sym}USDT&limit=50`
      )) as { bids?: unknown; asks?: unknown };
      rawBids = j?.bids;
      rawAsks = j?.asks;
      break;
    }
    case "binance": {
      const j = (await fetchJson(
        `https://fapi.binance.com/fapi/v1/depth?symbol=${sym}USDT&limit=50`
      )) as { bids?: unknown; asks?: unknown };
      rawBids = j?.bids;
      rawAsks = j?.asks;
      break;
    }
    case "bitget": {
      const j = (await fetchJson(
        `https://api.bitget.com/api/v2/mix/market/merge-depth?symbol=${sym}USDT&productType=usdt-futures&limit=50`
      )) as { data?: { bids?: unknown; asks?: unknown } };
      rawBids = j?.data?.bids;
      rawAsks = j?.data?.asks;
      break;
    }
    case "okx": {
      const instId = `${sym}-USDT-SWAP`;
      const j = (await fetchJson(
        `https://www.okx.com/api/v5/market/books?instId=${instId}&sz=50`
      )) as { data?: Array<{ bids?: unknown; asks?: unknown }> };
      rawBids = j?.data?.[0]?.bids;
      rawAsks = j?.data?.[0]?.asks;
      qtyScale = await okxCtVal(instId); // contracts → base coins
      break;
    }
    case "hyperliquid": {
      const j = (await fetchJson("https://api.hyperliquid.xyz/info", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ type: "l2Book", coin: sym }),
      })) as { levels?: Array<Array<{ px?: string; sz?: string }>> };
      const bids = j?.levels?.[0] ?? [];
      const asks = j?.levels?.[1] ?? [];
      rawBids = bids.map((l) => [l.px, l.sz]);
      rawAsks = asks.map((l) => [l.px, l.sz]);
      break;
    }
    default:
      throw new Error(`unknown venue: ${venue}`);
  }

  const book: Book = {
    bids: normalizeLevels(rawBids, qtyScale),
    asks: normalizeLevels(rawAsks, qtyScale),
  };
  // sanity: bids descending, asks ascending
  book.bids.sort((a, b) => b[0] - a[0]);
  book.asks.sort((a, b) => a[0] - b[0]);
  if (!book.bids.length || !book.asks.length) throw new Error("empty book");
  return book;
}

export async function fetchBooks(
  venues: [VenueId, VenueId],
  base: string
): Promise<{ a?: Book; b?: Book; errors: { a?: string; b?: string } }> {
  const [a, b] = venues;
  const errors: { a?: string; b?: string } = {};
  const [ra, rb] = await Promise.allSettled([fetchBook(a, base), fetchBook(b, base)]);
  const out: { a?: Book; b?: Book; errors: { a?: string; b?: string } } = { errors };
  if (ra.status === "fulfilled") out.a = ra.value;
  else errors.a = String(ra.reason?.message ?? ra.reason ?? "fetch failed");
  if (rb.status === "fulfilled") out.b = rb.value;
  else errors.b = String(rb.reason?.message ?? rb.reason ?? "fetch failed");
  return out;
}
