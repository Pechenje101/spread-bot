/**
 * Spread-convergence signal math — 1:1 port of the bot's
 * `scripts/market/spread_signal.py` (executable prices only, VWAP through book).
 *
 * Entry:  long = VWAP of asks on CHEAP venue, short = VWAP of bids on EXPENSIVE venue
 *         gross_entry_spread_pct = (short_entry − long_entry) / long_entry × 100
 * Exit:   long closes on bids of long venue, short closes on asks of short venue
 *         exit_spread_pct = (short_exit − long_exit) / long_exit × 100
 * Costs:  roundtrip_fee_pct = 2 × (fee_long + fee_short)
 *         net_edge = gross_entry − roundtrip − slippage_buffer − funding_buffer
 * Decisions: ENTRY when net_edge ≥ entry_threshold; EXIT when exit_spread ≤ exit_threshold
 */

import type { Book, Level } from "./venues";

export interface FillResult {
  avgPrice: number;
  filledQty: number;
  worstPrice: number;
  notional: number;
}

export const EMPTY_FILL: FillResult = { avgPrice: 0, filledQty: 0, worstPrice: 0, notional: 0 };

export function vwapFill(levels: Level[], qtyBase?: number): FillResult {
  if (!levels.length) return { ...EMPTY_FILL };
  if (qtyBase === undefined || qtyBase <= 0) {
    const [px, q] = levels[0];
    return { avgPrice: px, filledQty: q, worstPrice: px, notional: px * q };
  }
  let remaining = qtyBase;
  let cost = 0;
  let filled = 0;
  let worst = 0;
  for (const [px, q] of levels) {
    const take = Math.min(remaining, q);
    if (take <= 0) break;
    cost += px * take;
    filled += take;
    remaining -= take;
    worst = px;
    if (remaining <= 1e-12) break;
  }
  if (filled <= 0) return { ...EMPTY_FILL };
  const avg = cost / filled;
  return { avgPrice: avg, filledQty: filled, worstPrice: worst, notional: avg * filled };
}

export interface EntrySignal {
  ok: boolean;
  reason?: string;
  longVenue: "a" | "b";
  shortVenue: "a" | "b";
  qtyBaseTarget: number;
  qtyBaseFillable: number;
  depthShortfall: boolean;
  longEntryPrice: number;
  shortEntryPrice: number;
  longWorstPrice: number;
  shortWorstPrice: number;
  topAskA: number;
  topAskB: number;
  topBidA: number;
  topBidB: number;
  grossEntrySpreadPct: number;
  roundtripFeePct: number;
  netEdgePct: number;
}

export interface EntryOpts {
  tradeUsd: number;
  feeA: number; // taker % per side
  feeB: number;
  slippageBufferPct?: number;
  fundingBufferPct?: number;
}

export function computeEntrySignal(
  bookA: Book,
  bookB: Book,
  venueA: string,
  venueB: string,
  opts: EntryOpts
): EntrySignal {
  const askA = bookA.asks[0]?.[0] ?? 0;
  const askB = bookB.asks[0]?.[0] ?? 0;
  const bidA = bookA.bids[0]?.[0] ?? 0;
  const bidB = bookB.bids[0]?.[0] ?? 0;
  const base: EntrySignal = {
    ok: false,
    longVenue: "a",
    shortVenue: "b",
    qtyBaseTarget: 0,
    qtyBaseFillable: 0,
    depthShortfall: false,
    longEntryPrice: 0,
    shortEntryPrice: 0,
    longWorstPrice: 0,
    shortWorstPrice: 0,
    topAskA: askA,
    topAskB: askB,
    topBidA: bidA,
    topBidB: bidB,
    grossEntrySpreadPct: 0,
    roundtripFeePct: 0,
    netEdgePct: 0,
  };
  if (askA <= 0 || askB <= 0) return { ...base, reason: "invalid ask prices" };

  const refAsk = Math.min(askA, askB);
  const qtyBase = opts.tradeUsd / refAsk;

  // auto direction: cheaper venue (lower top ask) is the long leg
  const longIsA = askA <= askB;
  const longBook = longIsA ? bookA : bookB;
  const shortBook = longIsA ? bookB : bookA;
  const longFill = vwapFill(longBook.asks, qtyBase);
  const shortFill = vwapFill(shortBook.bids, qtyBase);
  if (longFill.filledQty <= 0 || shortFill.filledQty <= 0)
    return { ...base, reason: "empty book side on one/both venues" };

  const fillable = Math.min(longFill.filledQty, shortFill.filledQty);
  const longEntry = longFill.avgPrice;
  const shortEntry = shortFill.avgPrice;
  if (longEntry <= 0 || shortEntry <= 0)
    return { ...base, reason: "unfillable size in the books" };

  const gross = ((shortEntry - longEntry) / longEntry) * 100;
  const feeLong = longIsA ? opts.feeA : opts.feeB;
  const feeShort = longIsA ? opts.feeB : opts.feeA;
  const rtFee = 2 * (feeLong + feeShort);
  const netEdge = gross - rtFee - (opts.slippageBufferPct ?? 0) - (opts.fundingBufferPct ?? 0);

  return {
    ...base,
    ok: true,
    longVenue: longIsA ? "a" : "b",
    shortVenue: longIsA ? "b" : "a",
    qtyBaseTarget: qtyBase,
    qtyBaseFillable: fillable,
    depthShortfall: fillable < qtyBase * 0.999,
    longEntryPrice: longEntry,
    shortEntryPrice: shortEntry,
    longWorstPrice: longFill.worstPrice,
    shortWorstPrice: shortFill.worstPrice,
    grossEntrySpreadPct: round6(gross),
    roundtripFeePct: round6(rtFee),
    netEdgePct: round6(netEdge),
  };
}

export function decideEntry(sig: EntrySignal, entryThresholdPct: number): boolean {
  return sig.ok && !sig.depthShortfall && sig.netEdgePct >= entryThresholdPct;
}

export interface ExitSignal {
  ok: boolean;
  reason?: string;
  qtyBaseFillable: number;
  longExitPrice: number;
  shortExitPrice: number;
  exitSpreadPct: number;
  capturePct: number; // entry_spread − exit_spread (before fees)
}

export interface PositionCore {
  qtyBase: number;
  entrySpreadPct: number;
}

export function computeExitSignal(
  pos: PositionCore,
  bookLong: Book,
  bookShort: Book
): ExitSignal {
  const qty = pos.qtyBase;
  const longFill = vwapFill(bookLong.bids, qty);
  const shortFill = vwapFill(bookShort.asks, qty);
  if (longFill.filledQty <= 0 || shortFill.filledQty <= 0)
    return {
      ok: false,
      reason: "empty book side on one/both legs",
      qtyBaseFillable: 0,
      longExitPrice: 0,
      shortExitPrice: 0,
      exitSpreadPct: 0,
      capturePct: 0,
    };
  const longExit = longFill.avgPrice;
  const shortExit = shortFill.avgPrice;
  const exitSpread = ((shortExit - longExit) / longExit) * 100;
  return {
    ok: true,
    qtyBaseFillable: Math.min(longFill.filledQty, shortFill.filledQty),
    longExitPrice: longExit,
    shortExitPrice: shortExit,
    exitSpreadPct: round6(exitSpread),
    capturePct: round6(pos.entrySpreadPct - exitSpread),
  };
}

export function round6(x: number): number {
  return Math.round(x * 1e6) / 1e6;
}
