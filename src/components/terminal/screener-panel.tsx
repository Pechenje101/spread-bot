"use client";

/**
 * Screener — сетка живых графиков по всем монетам watchlist:
 * спарклайн расхождения (gross/net, линии порогов не нужны в мини-виде)
 * + спарклайн цены монеты на обеих биржах. Обновляется каждым тиком.
 * Спарклайны — чистый SVG (лёгкие, без recharts-оверХеда на 8×2 графиков).
 */

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import type { ChartPoint } from "./monitor";
import type { SymbolSnapshot, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, type VenueId } from "@/lib/venues";

const SPARK_MAX = 120; // точек в спарклайне скринера

interface SparkSeries {
  color: string;
  values: (number | undefined)[];
  fill?: boolean;
}

/** Мини-график: viewBox 0..100 × 0..40, stroke без искажений. */
function Sparkline({
  series,
  height,
  zeroLine = false,
  strokeWidth = 1.4,
}: {
  series: SparkSeries[];
  height: number;
  zeroLine?: boolean;
  strokeWidth?: number;
}) {
  const all: number[] = [];
  for (const s of series) for (const v of s.values) if (v !== undefined && Number.isFinite(v)) all.push(v);
  if (all.length < 2) {
    return (
      <div
        className="flex items-center justify-center text-[10px] text-muted-foreground"
        style={{ height }}
      >
        собираем тики…
      </div>
    );
  }
  let lo = Math.min(...all);
  let hi = Math.max(...all);
  if (zeroLine) {
    lo = Math.min(lo, 0);
    hi = Math.max(hi, 0);
  }
  if (hi - lo < 1e-9) {
    lo -= 1e-3;
    hi += 1e-3;
  }
  const pad = (hi - lo) * 0.12;
  lo -= pad;
  hi += pad;

  const H = 40;
  const n = Math.max(...series.map((s) => s.values.length));
  const x = (i: number) => (n <= 1 ? 0 : (i / (n - 1)) * 100);
  const y = (v: number) => H - ((v - lo) / (hi - lo)) * H;

  const paths = series.map((s) => {
    const pts: string[] = [];
    for (let i = 0; i < s.values.length; i++) {
      const v = s.values[i];
      if (v === undefined || !Number.isFinite(v)) continue;
      pts.push(`${pts.length ? "L" : "M"}${x(i).toFixed(2)},${y(v).toFixed(2)}`);
    }
    const d = pts.join(" ");
    const area =
      s.fill && pts.length > 1
        ? `${d} L${x(s.values.length - 1).toFixed(2)},${H} L${x(0).toFixed(2)},${H} Z`
        : null;
    return { d, area, color: s.color, fill: s.fill };
  });

  const y0 = y(0);

  return (
    <svg
      viewBox={`0 0 100 ${H}`}
      preserveAspectRatio="none"
      style={{ width: "100%", height, display: "block" }}
    >
      {zeroLine && y0 > 0 && y0 < H ? (
        <line
          x1={0}
          x2={100}
          y1={y0}
          y2={y0}
          stroke="oklch(0.5 0.015 265 / 60%)"
          strokeWidth={0.5}
          strokeDasharray="2 2"
          vectorEffect="non-scaling-stroke"
        />
      ) : null}
      {paths.map((p, i) => (
        <g key={i}>
          {p.area ? (
            <path d={p.area} fill={p.color} opacity={0.14} />
          ) : null}
          <path
            d={p.d}
            fill="none"
            stroke={p.color}
            strokeWidth={strokeWidth}
            vectorEffect="non-scaling-stroke"
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        </g>
      ))}
    </svg>
  );
}

function statusOf(snap: SymbolSnapshot | undefined): {
  label: string;
  cls: string;
  dot: string;
} {
  if (!snap || !snap.ok)
    return { label: "НЕТ ДАННЫХ", cls: "text-muted-foreground/70", dot: "bg-muted-foreground/40" };
  if (snap.position)
    return snap.position.exit
      ? { label: "ВЫХОД", cls: "text-amber-300", dot: "bg-amber-400 pulse-dot" }
      : { label: "В ПОЗИЦИИ", cls: "text-violet-300", dot: "bg-violet-400" };
  if (snap.entry)
    return { label: "ВХОД", cls: "text-emerald-300", dot: "bg-emerald-400 pulse-dot" };
  return { label: "ждём сигнал", cls: "text-muted-foreground", dot: "bg-muted-foreground/50" };
}

export function ScreenerPanel({
  settings,
  snapshots,
  histories,
  activeSymbol,
  onSelectSymbol,
}: {
  settings: TerminalSettings | undefined;
  snapshots: SymbolSnapshot[];
  histories: Record<string, ChartPoint[]>;
  activeSymbol: string;
  onSelectSymbol: (s: string) => void;
}) {
  const symbols = settings?.symbols ?? [];
  const venueAId = (settings?.venueA ?? "") as VenueId;
  const venueBId = (settings?.venueB ?? "") as VenueId;
  const nameOf = (id: VenueId) => VENUES[id]?.name ?? id;

  return (
    <Card>
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle className="text-sm font-medium">
            Скринер ·{" "}
            <span className="text-muted-foreground font-normal">
              живые графики расхождения и цены по всем монетам
            </span>
          </CardTitle>
          <div className="flex items-center gap-3 text-[11px] text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <span className="h-1.5 w-3 rounded-full bg-violet-400" /> gross
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-1.5 w-3 rounded-full bg-emerald-400" /> net
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-1.5 w-3 rounded-full bg-cyan-400" /> {nameOf(venueAId)}
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-1.5 w-3 rounded-full bg-orange-400" /> {nameOf(venueBId)}
            </span>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        {symbols.length === 0 ? (
          <p className="text-xs text-muted-foreground py-2">
            Добавьте монеты в watchlist — здесь появятся их живые графики.
          </p>
        ) : (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {symbols.map((sym) => {
              const snap = snapshots.find((x) => x.symbol === sym);
              const pts = (histories[sym] ?? []).slice(-SPARK_MAX);
              const st = statusOf(snap);
              const last = pts[pts.length - 1];
              const gross = snap?.sig?.grossEntrySpreadPct ?? last?.gross ?? 0;
              const net = snap?.sig?.netEdgePct ?? last?.net ?? 0;
              return (
                <button
                  key={sym}
                  onClick={() => onSelectSymbol(sym)}
                  className={`text-left rounded-lg border p-2.5 transition-colors hover:bg-accent/60 ${
                    activeSymbol === sym
                      ? "border-primary/50 bg-primary/5"
                      : "border-border"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2 mb-1">
                    <span className="flex items-center gap-1.5 min-w-0">
                      <span className={`h-1.5 w-1.5 rounded-full shrink-0 ${st.dot}`} />
                      <span className="num text-sm font-semibold truncate">{sym}</span>
                      <span className={`text-[10px] uppercase tracking-wide ${st.cls}`}>
                        {st.label}
                      </span>
                    </span>
                    <Badge
                      variant="outline"
                      className={`num text-[10px] px-1.5 shrink-0 ${
                        net >= (settings?.entryThresholdPct ?? 1e9)
                          ? "border-emerald-500/50 text-emerald-300"
                          : net >= 0
                            ? "text-foreground"
                            : "text-muted-foreground"
                      }`}
                    >
                      {net >= 0 ? "+" : ""}
                      {net.toFixed(3)}%
                    </Badge>
                  </div>
                  <Sparkline
                    height={44}
                    zeroLine
                    series={[
                      { color: "#a78bfa", values: pts.map((p) => p.gross), fill: true },
                      { color: "#34d399", values: pts.map((p) => p.net) },
                    ]}
                  />
                  <Sparkline
                    height={32}
                    series={[
                      { color: "#22d3ee", values: pts.map((p) => p.pxA) },
                      { color: "#fb923c", values: pts.map((p) => p.pxB) },
                    ]}
                  />
                  <div className="flex items-center justify-between text-[10px] text-muted-foreground mt-1 num">
                    <span>
                      <span className="text-cyan-400">{nameOf(venueAId)}</span>{" "}
                      {snap?.bookA ? fmtMid(snap.bookA.bid, snap.bookA.ask) : "—"}
                    </span>
                    <span>
                      <span className="text-orange-400">{nameOf(venueBId)}</span>{" "}
                      {snap?.bookB ? fmtMid(snap.bookB.bid, snap.bookB.ask) : "—"}
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function fmtMid(bid: number, ask: number): string {
  const mid = (bid + ask) / 2;
  const abs = Math.abs(mid);
  if (abs === 0) return "0";
  if (abs < 0.1) return mid.toFixed(6);
  if (abs < 100) return mid.toFixed(4);
  return mid.toFixed(2);
}
