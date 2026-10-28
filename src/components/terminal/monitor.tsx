"use client";

import { useMemo } from "react";
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  Line,
  XAxis,
  YAxis,
  Tooltip as RTooltip,
  ReferenceLine,
  CartesianGrid,
} from "recharts";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { AlertTriangle, ArrowDownRight, ArrowUpRight, Loader2 } from "lucide-react";
import type { SymbolSnapshot, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, type VenueId } from "@/lib/venues";
import { fmtPct, fmtPx, fmtQty, fmtTime, fmtUsd } from "@/lib/format";

export interface ChartPoint {
  t: number;
  gross: number;
  net: number;
}

interface MonitorProps {
  snapshot: SymbolSnapshot | undefined;
  settings: TerminalSettings | undefined;
  chart: ChartPoint[];
  busyOpen: boolean;
  busyClose: boolean;
  onOpen: () => void;
  onClose: () => void;
  lastTickMs: number | null;
}

function venueName(id: string): string {
  return VENUES[id as VenueId]?.name ?? id;
}

function StatusPill({ snap }: { snap: SymbolSnapshot | undefined }) {
  if (!snap) return <Badge variant="outline" className="text-muted-foreground">ЗАГРУЗКА…</Badge>;
  if (!snap.ok)
    return (
      <Badge variant="outline" className="border-destructive/50 text-destructive gap-1">
        <AlertTriangle className="h-3 w-3" /> НЕТ ДАННЫХ
      </Badge>
    );
  if (snap.position)
    return snap.position.exit ? (
      <Badge className="bg-amber-500/15 text-amber-400 border border-amber-500/40 gap-1 pulse-dot">
        <span className="h-1.5 w-1.5 rounded-full bg-amber-400" /> СИГНАЛ ВЫХОДА
      </Badge>
    ) : (
      <Badge className="bg-violet-500/15 text-violet-300 border border-violet-500/40 gap-1">
        <span className="h-1.5 w-1.5 rounded-full bg-violet-400" /> В ПОЗИЦИИ
      </Badge>
    );
  if (snap.entry)
    return (
      <Badge className="bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 gap-1 pulse-dot">
        <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" /> СИГНАЛ ВХОДА
      </Badge>
    );
  return (
    <Badge variant="outline" className="text-muted-foreground gap-1">
      <span className="h-1.5 w-1.5 rounded-full bg-muted-foreground/50" /> ОЖИДАНИЕ РАСХОЖДЕНИЯ
    </Badge>
  );
}

export function Monitor({
  snapshot,
  settings,
  chart,
  busyOpen,
  busyClose,
  onOpen,
  onClose,
  lastTickMs,
}: MonitorProps) {
  const sig = snapshot?.sig;
  const pos = snapshot?.position;
  const gross = sig?.grossEntrySpreadPct ?? 0;
  const net = sig?.netEdgePct ?? 0;
  const canOpen = Boolean(snapshot?.ok && sig && !pos && settings?.mode === "demo");
  const canClose = Boolean(pos && settings?.mode === "demo");

  const longIsA = sig ? sig.longVenue === "a" : true;
  const longVenueId = longIsA ? snapshot?.venueA : snapshot?.venueB;
  const shortVenueId = longIsA ? snapshot?.venueB : snapshot?.venueA;
  const longTop = longIsA ? snapshot?.bookA : snapshot?.bookB;
  const shortTop = longIsA ? snapshot?.bookB : snapshot?.bookA;

  const chartData = useMemo(() => chart.map((p) => ({ ...p, time: fmtTime(new Date(p.t).toISOString()) })), [chart]);
  const entryThreshold = settings?.entryThresholdPct ?? 0.6;

  return (
    <div className="flex flex-col gap-4 min-w-0">
      {/* ── Gauge row ── */}
      <Card className="panel-glow">
        <CardHeader className="pb-2 flex flex-row items-start justify-between space-y-0">
          <div>
            <CardTitle className="text-sm font-medium text-muted-foreground">
              Монитор спреда ·{" "}
              <span className="text-foreground num text-base font-semibold">{snapshot?.symbol ?? "—"}</span>
            </CardTitle>
            <p className="text-xs text-muted-foreground mt-1">
              {venueName(snapshot?.venueA ?? "")} ↔ {venueName(snapshot?.venueB ?? "")}
              {lastTickMs ? (
                <span className="ml-2 inline-flex items-center gap-1">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 pulse-dot" />
                  обновлено {fmtTime(new Date(lastTickMs).toISOString())}
                </span>
              ) : null}
            </p>
          </div>
          <StatusPill snap={snapshot} />
        </CardHeader>
        <CardContent>
          {!snapshot || !snapshot.ok ? (
            <div className="py-6 text-sm text-muted-foreground">
              {snapshot?.reason ?? "Ожидание данных…"}
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-3">
              <div>
                <p className="text-xs text-muted-foreground mb-1">Исполняемое расхождение (gross)</p>
                <p className={`num text-4xl font-semibold ${gross >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                  {fmtPct(gross)}
                </p>
                <p className="text-xs text-muted-foreground mt-1 num">
                  круг комиссий: {sig ? sig.roundtripFeePct.toFixed(3) : "—"}%
                  {settings?.slippageBufferPct ? ` + буферы ${settings.slippageBufferPct}%` : ""}
                </p>
              </div>
              <div>
                <p className="text-xs text-muted-foreground mb-1">Net edge (после всех издержек)</p>
                <p className={`num text-4xl font-semibold ${net >= (settings?.entryThresholdPct ?? 1e9) ? "text-emerald-400" : net >= 0 ? "text-foreground" : "text-muted-foreground"}`}>
                  {fmtPct(net)}
                </p>
                <p className="text-xs text-muted-foreground mt-1">
                  порог входа: <span className="num">{settings?.entryThresholdPct ?? "—"}%</span>
                </p>
              </div>
              <div className="flex flex-col justify-between gap-3">
                {pos ? (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1">Нереализованный PnL пары</p>
                    <p className={`num text-3xl font-semibold ${pos.unrealizedPnlUsd >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                      {pos.unrealizedPnlUsd >= 0 ? "+" : ""}
                      {fmtUsd(pos.unrealizedPnlUsd)}{" "}
                      <span className="text-base text-muted-foreground">({fmtPct(pos.unrealizedPct, 2)})</span>
                    </p>
                    <p className="text-xs text-muted-foreground mt-1 num">
                      выходной спред: {fmtPct(pos.exitSpreadPct)} · порог выхода {settings?.exitThresholdPct}% · удержание {pos.holdMinutes} мин
                    </p>
                  </div>
                ) : (
                  <div>
                    <p className="text-xs text-muted-foreground mb-1">Целевой объём пары</p>
                    <p className="num text-3xl font-semibold">${fmtUsd(settings?.tradeUsdPerPair ?? 0, 0)}</p>
                    <p className="text-xs text-muted-foreground mt-1 num">
                      {sig ? `заполнение: ${fmtQty(sig.qtyBaseTarget)} ${snapshot.symbol}` : ""}
                      {sig?.depthShortfall ? (
                        <span className="text-amber-400"> · глубины не хватает</span>
                      ) : null}
                    </p>
                  </div>
                )}
                <div className="flex gap-2">
                  {pos ? (
                    <Button
                      className="flex-1 bg-amber-500/90 hover:bg-amber-500 text-black font-medium"
                      onClick={onClose}
                      disabled={!canClose || busyClose}
                    >
                      {busyClose ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowDownRight className="h-4 w-4" />}
                      Закрыть спред
                    </Button>
                  ) : (
                    <TooltipProvider>
                      <Tooltip>
                        <TooltipTrigger asChild>
                          <Button
                            className="flex-1 font-medium"
                            onClick={onOpen}
                            disabled={!canOpen || busyOpen}
                          >
                            {busyOpen ? <Loader2 className="h-4 w-4 animate-spin" /> : <ArrowUpRight className="h-4 w-4" />}
                            Открыть спред
                          </Button>
                        </TooltipTrigger>
                        {!canOpen && (
                          <TooltipContent side="bottom">
                            {settings?.mode === "real"
                              ? "В режиме real исполнение выполняет локальный CLI-бот"
                              : !snapshot.ok
                                ? "Нет данных стакана"
                                : "Нет открытой возможности (или уже есть позиция)"}
                          </TooltipContent>
                        )}
                      </Tooltip>
                    </TooltipProvider>
                  )}
                </div>
              </div>
            </div>
          )}
          {snapshot?.action ? (
            <p className="mt-3 text-xs text-emerald-300/90 bg-emerald-500/10 border border-emerald-500/20 rounded-md px-2 py-1.5">
              {snapshot.action}
            </p>
          ) : null}
        </CardContent>
      </Card>

      {/* ── Chart ── */}
      <Card>
        <CardHeader className="pb-0">
          <CardTitle className="text-sm font-medium text-muted-foreground">
            История спреда · gross (фиолет.) и net edge (зелён.) · % · порог входа {entryThreshold}%
          </CardTitle>
        </CardHeader>
        <CardContent className="h-56 pt-2">
          {chartData.length < 2 ? (
            <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
              Собираем данные тиков… (обновление каждые ~3 с, пока открыта вкладка)
            </div>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <AreaChart data={chartData} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
                <defs>
                  <linearGradient id="grossFill" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#a78bfa" stopOpacity={0.35} />
                    <stop offset="100%" stopColor="#a78bfa" stopOpacity={0.02} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" stroke="oklch(0.35 0.02 265 / 40%)" />
                <XAxis dataKey="time" tick={{ fontSize: 10, fill: "#8b90a0" }} tickLine={false} axisLine={false} minTickGap={40} />
                <YAxis tick={{ fontSize: 10, fill: "#8b90a0" }} tickLine={false} axisLine={false} tickFormatter={(v: number) => `${v}%`} width={64} domain={["auto", "auto"]} />
                <RTooltip
                  contentStyle={{
                    background: "oklch(0.19 0.02 265)",
                    border: "1px solid oklch(0.34 0.02 265 / 55%)",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                  formatter={(value: number | string, name: string) => [
                    `${Number(value).toFixed(3)}%`,
                    name === "gross" ? "gross спред" : "net edge",
                  ]}
                />
                <ReferenceLine y={0} stroke="oklch(0.5 0.015 265)" strokeDasharray="2 4" />
                <ReferenceLine y={entryThreshold} stroke="#fbbf24" strokeDasharray="6 4" label={{ value: "вход", fontSize: 10, fill: "#fbbf24", position: "right" }} />
                <Area type="monotone" dataKey="gross" stroke="#a78bfa" strokeWidth={1.6} fill="url(#grossFill)" isAnimationActive={false} />
                <Line type="monotone" dataKey="net" stroke="#34d399" strokeWidth={1.4} dot={false} isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          )}
        </CardContent>
      </Card>

      {/* ── Legs ── */}
      <div className="grid gap-4 md:grid-cols-2">
        <LegCard
          title={venueName(longVenueId ?? "")}
          role="long"
          top={longTop}
          vwap={sig?.longEntryPrice}
          worst={sig?.longWorstPrice}
          fee={longIsA ? settings?.feeA : settings?.feeB}
          symbol={snapshot?.symbol}
          qty={sig?.qtyBaseTarget}
        />
        <LegCard
          title={venueName(shortVenueId ?? "")}
          role="short"
          top={shortTop}
          vwap={sig?.shortEntryPrice}
          worst={sig?.shortWorstPrice}
          fee={longIsA ? settings?.feeB : settings?.feeA}
          symbol={snapshot?.symbol}
          qty={sig?.qtyBaseTarget}
        />
      </div>
    </div>
  );
}

function LegCard({
  title,
  role,
  top,
  vwap,
  worst,
  fee,
  symbol,
  qty,
}: {
  title: string;
  role: "long" | "short";
  top?: { bid: number; ask: number };
  vwap?: number;
  worst?: number;
  fee?: number;
  symbol?: string;
  qty?: number;
}) {
  const isLong = role === "long";
  return (
    <Card className={isLong ? "border-emerald-500/25" : "border-rose-500/25"}>
      <CardHeader className="pb-2 flex flex-row items-center justify-between space-y-0">
        <CardTitle className="text-sm font-semibold">{title}</CardTitle>
        <Badge className={isLong ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40" : "bg-rose-500/15 text-rose-300 border border-rose-500/40"}>
          {isLong ? <ArrowUpRight className="h-3 w-3 mr-1" /> : <ArrowDownRight className="h-3 w-3 mr-1" />}
          {isLong ? "ЛОНГ (дешёвая)" : "ШОРТ (дорогая)"}
        </Badge>
      </CardHeader>
      <CardContent className="text-sm">
        <div className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          <span className="text-muted-foreground">Лучший bid</span>
          <span className="num text-right">{fmtPx(top?.bid)}</span>
          <span className="text-muted-foreground">Лучший ask</span>
          <span className="num text-right">{fmtPx(top?.ask)}</span>
          <span className="text-muted-foreground">
            {isLong ? "VWAP покупки (ask)" : "VWAP продажи (bid)"}
          </span>
          <span className={`num text-right font-medium ${isLong ? "text-emerald-300" : "text-rose-300"}`}>
            {fmtPx(vwap)}
          </span>
          <span className="text-muted-foreground">Худший уровень</span>
          <span className="num text-right text-muted-foreground">{fmtPx(worst)}</span>
          <span className="text-muted-foreground">Taker-комиссия</span>
          <span className="num text-right">{fee !== undefined ? `${fee}%` : "—"}</span>
          <span className="text-muted-foreground">Объём ноги</span>
          <span className="num text-right">
            {qty && symbol ? `${fmtQty(qty)} ${symbol}` : "—"}
          </span>
        </div>
      </CardContent>
    </Card>
  );
}
