"use client";

import { useMemo } from "react";
import {
  ResponsiveContainer,
  AreaChart,
  Area,
  LineChart,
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { AlertTriangle, ArrowDownRight, ArrowUpRight, Loader2, Pause, Play, SlidersHorizontal, Zap } from "lucide-react";
import type { SymbolSnapshot, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, type VenueId } from "@/lib/venues";
import { fmtPct, fmtPx, fmtQty, fmtTime, fmtUsd } from "@/lib/format";
import { NumField } from "./num-field";
import { Hint } from "./hint";

export interface ChartPoint {
  t: number;
  gross: number;
  net: number;
  pxA?: number; // mid-цена монеты на бирже A
  pxB?: number; // mid-цена монеты на бирже B
}

/** Вертикальная отметка события (вход/выход позиции) на графиках. */
export interface ChartMarker {
  t: number;
  label: string;
  color: string;
}

interface MonitorProps {
  snapshot: SymbolSnapshot | undefined;
  settings: TerminalSettings | undefined;
  chart: ChartPoint[];
  markers: ChartMarker[];
  busyOpen: boolean;
  busyClose: boolean;
  onOpen: () => void;
  onClose: () => void;
  lastTickMs: number | null;
  paused: boolean;
  onTogglePause: () => void;
  pollMs: number;
  onPollMsChange: (ms: number) => void;
  /** живой возраст котировок активной пары (WS), мс; null — WS недоступен */
  wsFeedAgeMs: number | null;
  /** быстрое изменение объёма/плеча (сохраняется сразу в настройки) */
  onQuickSettings: (patch: { tradeUsdPerPair?: number; leverage?: number }) => void;
}

function venueName(id: string): string {
  return VENUES[id as VenueId]?.name ?? id;
}

/** Источник котировок: живые WS-стаканы или REST-поллинг. */
function QuoteSourceBadge({ snap, wsLive }: { snap: SymbolSnapshot | undefined; wsLive: boolean }) {
  if (!snap?.ok) return null;
  if (wsLive)
    return (
      <Badge className="bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 gap-1">
        <Zap className="h-3 w-3" /> WS
      </Badge>
    );
  return <Badge variant="outline" className="text-muted-foreground">REST</Badge>;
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
  markers,
  busyOpen,
  busyClose,
  onOpen,
  onClose,
  lastTickMs,
  paused,
  onTogglePause,
  pollMs,
  onPollMsChange,
  wsFeedAgeMs,
  onQuickSettings,
}: MonitorProps) {
  const sig = snapshot?.sig;
  const pos = snapshot?.position;
  const gross = sig?.grossEntrySpreadPct ?? 0;
  const net = sig?.netEdgePct ?? 0;
  const canOpen = Boolean(snapshot?.ok && sig && !pos && settings?.mode === "demo");
  const canClose = Boolean(pos && settings?.mode === "demo");

  // «Итог простыми словами»: одна фраза, объясняющая текущее состояние и что делать
  let plainStatus: string | null = null;
  let plainDot = "bg-muted-foreground/50";
  if (snapshot?.ok && sig) {
    if (pos?.exit) {
      plainStatus =
        "Условие выхода достигнуто — закройте спред и заберите результат (при включённой авто-торговле бот закроет сам).";
      plainDot = "bg-amber-400";
    } else if (pos) {
      plainStatus = `Позиция в рынке: вход был при расхождении ${fmtPct(pos.entrySpreadPct)}. Прибыль зафиксируется, когда оно сузится до ${settings?.exitThresholdPct ?? "—"}%.`;
      plainDot = "bg-violet-400";
    } else if (snapshot.entry) {
      plainStatus = `Открывать спред сейчас выгодно: чистая выгода ${fmtPct(net)} не ниже порога ${settings?.entryThresholdPct ?? "—"}%.`;
      plainDot = "bg-emerald-400";
    } else {
      plainStatus = `Вход пока невыгоден: чистая выгода ${fmtPct(net)} ниже порога ${settings?.entryThresholdPct ?? "—"}% — ждём, пока цены сильнее разойдутся.`;
    }
  }

  const longIsA = sig ? sig.longVenue === "a" : true;
  const longVenueId = longIsA ? snapshot?.venueA : snapshot?.venueB;
  const shortVenueId = longIsA ? snapshot?.venueB : snapshot?.venueA;
  const longTop = longIsA ? snapshot?.bookA : snapshot?.bookB;
  const shortTop = longIsA ? snapshot?.bookB : snapshot?.bookA;

  const chartData = useMemo(() => chart, [chart]);
  const entryThreshold = settings?.entryThresholdPct ?? 0.6;
  const exitThreshold = settings?.exitThresholdPct ?? 0.2;
  const venueAId = (snapshot?.venueA ?? settings?.venueA ?? "") as VenueId;
  const venueBId = (snapshot?.venueB ?? settings?.venueB ?? "") as VenueId;

  // маркеры, попадающие в текущее окно графика (категориальных прыжков нет — ось числовая)
  const winMarkers = useMemo(() => {
    if (chartData.length < 2 || !markers.length) return [];
    const t0 = chartData[0].t;
    const t1 = chartData[chartData.length - 1].t;
    return markers.filter((m) => m.t >= t0 && m.t <= t1);
  }, [chartData, markers]);

  // Y-домен расхождения: всегда вмещает обе линии порогов, чтобы они не пропадали из кадра
  const spreadDomain = useMemo<[number, number]>(() => {
    let lo = Math.min(0, exitThreshold);
    let hi = Math.max(0, entryThreshold);
    for (const p of chartData) {
      if (p.gross < lo) lo = p.gross;
      if (p.gross > hi) hi = p.gross;
      if (p.net < lo) lo = p.net;
      if (p.net > hi) hi = p.net;
    }
    const pad = Math.max((hi - lo) * 0.08, 0.02);
    return [Math.round((lo - pad) * 1000) / 1000, Math.round((hi + pad) * 1000) / 1000];
  }, [chartData, entryThreshold, exitThreshold]);

  const timeAxis = (
    <XAxis
      dataKey="t"
      type="number"
      domain={["dataMin", "dataMax"]}
      tick={{ fontSize: 10, fill: "#8b90a0" }}
      tickLine={false}
      axisLine={false}
      minTickGap={40}
      tickFormatter={(v: number) => fmtTime(new Date(v).toISOString())}
    />
  );

  const spreadTooltip = (
    <RTooltip
      contentStyle={{
        background: "oklch(0.19 0.02 265)",
        border: "1px solid oklch(0.34 0.02 265 / 55%)",
        borderRadius: 8,
        fontSize: 12,
      }}
      labelFormatter={(t) => fmtTime(new Date(Number(t)).toISOString())}
      formatter={(value: number | string, name: string) => [
        `${Number(value).toFixed(3)}%`,
        name === "gross" ? "gross спред" : "net edge",
      ]}
    />
  );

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
              {wsFeedAgeMs !== null ? (
                <span className="ml-2 inline-flex items-center gap-1 text-emerald-300">
                  <Zap className="h-3 w-3" />
                  WS-стаканы · {(wsFeedAgeMs / 1000).toFixed(1)} с назад
                </span>
              ) : lastTickMs ? (
                <span className="ml-2 inline-flex items-center gap-1">
                  <span className="h-1.5 w-1.5 rounded-full bg-emerald-400 pulse-dot" />
                  обновлено {fmtTime(new Date(lastTickMs).toISOString())}
                </span>
              ) : null}
            </p>
          </div>
          <div className="flex flex-col items-end gap-1.5">
            <StatusPill snap={snapshot} />
            <QuoteSourceBadge snap={snapshot} wsLive={wsFeedAgeMs !== null && snapshot?.quoteSource === "ws"} />
          </div>
        </CardHeader>
        <CardContent>
          {!snapshot || !snapshot.ok ? (
            <div className="py-6 text-sm text-muted-foreground">
              {snapshot?.reason ?? "Ожидание данных…"}
            </div>
          ) : (
            <div className="grid gap-4 sm:grid-cols-3">
              {plainStatus ? (
                <p className="sm:col-span-3 text-xs text-muted-foreground bg-muted/40 border border-border rounded-md px-2.5 py-1.5 leading-relaxed">
                  <span className={`mr-1.5 inline-block h-1.5 w-1.5 rounded-full align-middle ${plainDot}`} />
                  {plainStatus}
                </p>
              ) : null}
              <div>
                <p className="text-xs text-muted-foreground mb-1 inline-flex items-center gap-1.5">
                  Исполняемое расхождение (gross)
                  <Hint text="На сколько % сейчас разошлись цены бирж: покупка на дешёвой + продажа на дорогой, до вычета комиссий. Считается по ask/bid с учётом глубины стакана (VWAP), поэтому «исполняемое»." />
                </p>
                <p className={`num text-4xl font-semibold ${gross >= 0 ? "text-emerald-400" : "text-rose-400"}`}>
                  {fmtPct(gross)}
                </p>
                <p className="text-xs text-muted-foreground mt-1 num">
                  круг комиссий: {sig ? sig.roundtripFeePct.toFixed(3) : "—"}%
                  {settings?.slippageBufferPct ? ` + буферы ${settings.slippageBufferPct}%` : ""}
                </p>
              </div>
              <div>
                <p className="text-xs text-muted-foreground mb-1 inline-flex items-center gap-1.5">
                  Чистая выгода (net edge)
                  <Hint text="Та же разница цен, но минус все комиссии и запасы (проскальзывание, funding). Именно это число сравнивается с порогом входа: пока ниже — входить не стоит." />
                </p>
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
                    <p className="text-xs text-muted-foreground mb-1 inline-flex items-center gap-1.5">
                      Нереализованный PnL пары
                      <Hint text="Прибыль или убыток открытой позиции, если закрыть обе ноги прямо сейчас по текущим ценам, минус комиссии обеих сделок. Показан и в % от залога позиции." />
                    </p>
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
                    <p className="text-xs text-muted-foreground mb-1 inline-flex items-center gap-1.5">
                      Целевой объём пары
                      <Hint text="Сколько долларов пойдёт в каждую ногу. «Заполнение» — сколько монет реально влезет по текущей глубине стакана: если глубины не хватает, объём уменьшается." />
                    </p>
                    <p className="num text-3xl font-semibold">${fmtUsd(settings?.tradeUsdPerPair ?? 0, 0)}</p>
                    <p className="text-xs text-muted-foreground mt-1 num">
                      {sig ? `заполнение: ${fmtQty(sig.qtyBaseTarget)} ${snapshot.symbol}` : ""}
                      {sig?.depthShortfall ? (
                        <span className="text-amber-400"> · глубины не хватает</span>
                      ) : null}
                    </p>
                  </div>
                )}
                <QuickSizeControls settings={settings} posOpen={Boolean(pos)} onQuickSettings={onQuickSettings} />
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
                                : pos
                                  ? "Позиция уже открыта"
                                  : "Сигнала входа сейчас нет"}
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

      {/* ── Chart: divergence (real-time) ── */}
      <Card>
        <CardHeader className="pb-0">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle className="text-sm font-medium text-muted-foreground">
              Расхождение ·{" "}
              <span className="text-foreground num font-semibold">{snapshot?.symbol ?? "—"}</span>
              <span className="hidden sm:inline">
                {" "}· gross (фиолет.) / net edge (зелён.) · %
              </span>
            </CardTitle>
            <div className="flex items-center gap-2">
              {paused ? (
                <Badge variant="outline" className="text-amber-400 border-amber-500/40 gap-1">
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-400" /> ПАУЗА
                </Badge>
              ) : null}
              <Select value={String(pollMs)} onValueChange={(v) => onPollMsChange(Number(v))}>
                <SelectTrigger className="h-7 w-[86px] text-xs" aria-label="Интервал обновления">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="3000">3 сек</SelectItem>
                  <SelectItem value="5000">5 сек</SelectItem>
                  <SelectItem value="10000">10 сек</SelectItem>
                  <SelectItem value="30000">30 сек</SelectItem>
                </SelectContent>
              </Select>
              <Button
                variant="outline"
                size="sm"
                className="h-7 gap-1.5 px-2.5 text-xs"
                onClick={onTogglePause}
              >
                {paused ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                {paused ? "Пуск" : "Пауза"}
              </Button>
            </div>
          </div>
        </CardHeader>
        <CardContent className="h-52 pt-2">
          {chartData.length < 2 ? (
            <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
              Собираем данные тиков… (живое обновление раз в {Math.round(pollMs / 1000)} с, пока открыта вкладка)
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
                {timeAxis}
                <YAxis tick={{ fontSize: 10, fill: "#8b90a0" }} tickLine={false} axisLine={false} tickFormatter={(v: number) => `${v}%`} width={64} domain={spreadDomain} />
                {spreadTooltip}
                <ReferenceLine y={0} stroke="oklch(0.5 0.015 265)" strokeDasharray="2 4" />
                <ReferenceLine y={entryThreshold} stroke="#fbbf24" strokeDasharray="6 4" label={{ value: "вход", fontSize: 10, fill: "#fbbf24", position: "right" }} />
                <ReferenceLine y={exitThreshold} stroke="#38bdf8" strokeDasharray="4 4" label={{ value: "выход", fontSize: 10, fill: "#38bdf8", position: "right" }} />
                {winMarkers.map((m, i) => (
                  <ReferenceLine
                    key={`${m.t}-${i}`}
                    x={m.t}
                    stroke={m.color}
                    strokeDasharray="2 3"
                    label={{ value: m.label, fontSize: 10, fill: m.color, position: "insideTopLeft" }}
                  />
                ))}
                <Area type="monotone" dataKey="gross" stroke="#a78bfa" strokeWidth={1.6} fill="url(#grossFill)" isAnimationActive={false} />
                <Line type="monotone" dataKey="net" stroke="#34d399" strokeWidth={1.4} dot={false} isAnimationActive={false} />
              </AreaChart>
            </ResponsiveContainer>
          )}
        </CardContent>

        {/* ── Цена монеты на обеих биржах (mid, реал-тайм) ── */}
        <div className="px-6 pb-1">
          <div className="flex flex-wrap items-center justify-between gap-2 pt-2">
            <p className="text-xs text-muted-foreground">
              Цена · <span className="text-foreground num font-semibold">{snapshot?.symbol ?? "—"}</span> · mid bid/ask по биржам
            </p>
            <div className="flex items-center gap-3 text-[11px] text-muted-foreground">
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-cyan-400" /> {venueName(venueAId)}
              </span>
              <span className="inline-flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-full bg-orange-400" /> {venueName(venueBId)}
              </span>
            </div>
          </div>
        </div>
        <CardContent className="h-40 pt-1 pb-4">
          {chartData.length < 2 ? (
            <div className="h-full flex items-center justify-center text-sm text-muted-foreground">
              Ждём тиков для графика цены…
            </div>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={chartData} margin={{ top: 6, right: 8, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="oklch(0.35 0.02 265 / 40%)" />
                {timeAxis}
                <YAxis
                  tick={{ fontSize: 10, fill: "#8b90a0" }}
                  tickLine={false}
                  axisLine={false}
                  width={64}
                  domain={["auto", "auto"]}
                  tickFormatter={(v: number) => fmtPx(v)}
                />
                <RTooltip
                  contentStyle={{
                    background: "oklch(0.19 0.02 265)",
                    border: "1px solid oklch(0.34 0.02 265 / 55%)",
                    borderRadius: 8,
                    fontSize: 12,
                  }}
                  labelFormatter={(t) => fmtTime(new Date(Number(t)).toISOString())}
                  formatter={(value: number | string, name: string) => [
                    fmtPx(Number(value)),
                    name === "pxA" ? venueName(venueAId) : venueName(venueBId),
                  ]}
                />
                {winMarkers.map((m, i) => (
                  <ReferenceLine
                    key={`${m.t}-${i}`}
                    x={m.t}
                    stroke={m.color}
                    strokeDasharray="2 3"
                  />
                ))}
                <Line type="monotone" dataKey="pxA" stroke="#22d3ee" strokeWidth={1.5} dot={false} isAnimationActive={false} connectNulls={false} />
                <Line type="monotone" dataKey="pxB" stroke="#fb923c" strokeWidth={1.5} dot={false} isAnimationActive={false} connectNulls={false} />
              </LineChart>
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
          <span className="text-muted-foreground inline-flex items-center gap-1">
            {isLong ? "VWAP покупки (ask)" : "VWAP продажи (bid)"}
            <Hint text="Средняя цена, по которой реально заполнится весь объём (учитывает глубину стакана), а не только лучшая цена вверху." />
          </span>
          <span className={`num text-right font-medium ${isLong ? "text-emerald-300" : "text-rose-300"}`}>
            {fmtPx(vwap)}
          </span>
          <span className="text-muted-foreground inline-flex items-center gap-1">
            Худший уровень
            <Hint text="Цена самого дальнего уровня стакана, который придётся «съесть», чтобы набрать объём. Чем она ближе к лучшей цене — тем глубже рынок и меньше проскальзывание." />
          </span>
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

/** Быстрый контроль объёма и плеча прямо в мониторе — сохраняется сразу. */
function QuickSizeControls({
  settings,
  posOpen,
  onQuickSettings,
}: {
  settings: TerminalSettings | undefined;
  posOpen: boolean;
  onQuickSettings: (patch: { tradeUsdPerPair?: number; leverage?: number }) => void;
}) {
  if (!settings) return null;
  const vol = settings.tradeUsdPerPair;
  const lev = Math.max(1, settings.leverage);
  const margin = (2 * vol) / lev;
  return (
    <div className="rounded-md border border-border px-3 py-2.5 space-y-2">
      <div className="flex items-center justify-between">
        <p className="text-xs font-medium inline-flex items-center gap-1.5">
          <SlidersHorizontal className="h-3.5 w-3.5 text-muted-foreground" />
          Размер / плечо
        </p>
        <p className="text-[11px] text-muted-foreground num inline-flex items-center gap-1">
          маржа пары ≈ ${fmtUsd(margin, 0)}
          <Hint text="Деньги, зарезервированные под обе ноги сделки: объём × 2 ÷ плечо. Свободная маржа счёта уменьшается на эту сумму." />
          {posOpen ? " · новая позиция" : ""}
        </p>
      </div>
      <div className="grid grid-cols-2 gap-2">
        <NumField
          id="quickTradeUsd"
          label="Объём на ногу"
          value={vol}
          onCommit={(n) => onQuickSettings({ tradeUsdPerPair: n })}
          step="50"
          suffix="$"
        />
        <NumField
          id="quickLeverage"
          label="Плечо"
          value={settings.leverage}
          onCommit={(n) => onQuickSettings({ leverage: n })}
          step="1"
          suffix="x"
        />
      </div>
    </div>
  );
}
