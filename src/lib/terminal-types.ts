/** Client-side types mirroring the JSON shapes returned by the API routes. */

export interface BookTop {
  bid: number;
  ask: number;
}

export interface SignalView {
  longVenue: string; // venue id, e.g. "aster"
  shortVenue: string;
  grossEntrySpreadPct: number;
  netEdgePct: number;
  roundtripFeePct: number;
  depthShortfall: boolean;
  qtyBaseTarget: number;
  longEntryPrice: number;
  shortEntryPrice: number;
  longWorstPrice: number;
  shortWorstPrice: number;
}

export interface PositionView {
  id: string;
  openedAt: string;
  holdMinutes: number;
  entrySpreadPct: number;
  entryNetEdgePct: number;
  unrealizedPnlUsd: number;
  unrealizedPct: number;
  exitSpreadPct: number;
  exit: boolean;
  longExitPrice: number;
  shortExitPrice: number;
}

export interface SymbolSnapshot {
  symbol: string;
  ok: boolean;
  reason?: string;
  venueA: string;
  venueB: string;
  bookA?: BookTop;
  bookB?: BookTop;
  quoteSource?: "ws" | "rest"; // обе ноги из WS-стаканов (quotes-ws) или REST
  sig?: SignalView;
  entry: boolean;
  position?: PositionView;
  action?: string;
}

export interface DemoAccount {
  startingBalanceUsdt: number;
  balanceUsdt: number;
  marginLockedUsdt: number;
  freeMarginUsdt: number;
  equityUsdt: number;
  unrealizedPnlUsdt: number;
  realizedGrossPnlUsdt: number;
  feesPaidUsdt: number;
  realizedNetPnlUsdt: number;
  tradesClosed: number;
  openCount: number;
  wins: number;
  losses: number;
  winratePct: number | null;
  returnPct: number | null;
}

export interface TerminalSettings {
  mode: string; // demo | real
  symbols: string[];
  venueA: string;
  venueB: string;
  feeA: number;
  feeB: number;
  entryThresholdPct: number;
  exitThresholdPct: number;
  tradeUsdPerPair: number;
  leverage: number;
  maxOpenPairs: number;
  slippageBufferPct: number;
  fundingBufferPct: number;
  stopLossWidenPct: number;
  maxHoldMinutes: number;
  reentryCooldownSec: number;
  // maker-вход для экспортируемого конфига CLI-бота (real-режим бота)
  makerEntry: boolean;
  makerTimeoutSec: number;
  autoTrade: boolean;
  demoStartingBalanceUsdt: number;
}

export interface TickResponse {
  serverTimeMs: number;
  mode: string;
  snapshots: SymbolSnapshot[];
  account: DemoAccount;
  settings: TerminalSettings;
}

export interface PositionRow {
  id: string;
  mode: string;
  symbol: string;
  venueLong: string;
  venueShort: string;
  qtyBase: number;
  tradeUsd: number;
  leverage: number;
  entryLongPrice: number;
  entryShortPrice: number;
  entrySpreadPct: number;
  entryNetEdgePct: number;
  feesOpenUsd: number;
  /** taker-ставки (%) ног, зафиксированные на позиции при открытии; null — позиции старого формата */
  feeLongPct: number | null;
  feeShortPct: number | null;
  status: string;
  exitLongPrice: number | null;
  exitShortPrice: number | null;
  exitSpreadPct: number | null;
  feesCloseUsd: number | null;
  grossPnlUsd: number | null;
  netPnlUsd: number | null;
  closeReason: string | null;
  openedAt: string;
  closedAt: string | null;
}

export interface SpreadSampleRow {
  id: string;
  symbol: string;
  venueA: string;
  venueB: string;
  entrySpreadPct: number;
  netEdgePct: number;
  midA: number | null;
  midB: number | null;
  positionOpen: boolean;
  createdAt: string;
}

export interface StateResponse {
  settings: TerminalSettings;
  symbols: string[];
  account: DemoAccount;
  openPositions: PositionRow[];
  closedPositions: PositionRow[];
  samples: SpreadSampleRow[];
}

/* ── каталог монет для выбора (24h объёмы по паре бирж) ── */

export interface SymbolCatalogItem {
  base: string;
  volUsd: number; // min(24h объём) по двум биржам, USDT
  chgA: number | null; // 24h изменение цены, %
  chgB: number | null;
}

export interface SymbolCatalogResponse {
  ok: boolean;
  reason?: string;
  venueA: string;
  venueB: string;
  items: SymbolCatalogItem[];
  cached?: boolean;
  /** true when one venue's catalog failed — the list may be incomplete */
  partial?: boolean;
}

/* ── credential status (read-only bridge, значения секретов не покидают машину) ── */

export interface CredKeyStatus {
  name: string;
  label: string;
  kind: "identifier" | "secret";
  present: boolean;
  source: "env" | "store" | null;
  mask: string | null;
}

export interface CredFlagStatus {
  name: string;
  label: string;
  required: boolean;
  on: boolean;
}

export interface CredVenueStatus {
  id: string;
  name: string;
  type: "cex" | "dex";
  ready: boolean;
  missing: string[];
  failFastMissing: string[];
  keys: CredKeyStatus[];
  optionalKeys: CredKeyStatus[];
  flags: CredFlagStatus[];
}

export interface CredentialsResponse {
  ok: boolean;
  reason?: string;
  backend?: { id: string; note: string };
  generatedAt?: string;
  venues?: CredVenueStatus[];
  telegram?: { ready: boolean; keys: CredKeyStatus[] };
}
