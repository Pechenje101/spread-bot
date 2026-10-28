"use client";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Separator } from "@/components/ui/separator";
import { Loader2, X } from "lucide-react";
import type {
  DemoAccount,
  PositionRow,
  SymbolSnapshot,
} from "@/lib/terminal-types";
import { fmtDateTime, fmtPct, fmtPx, fmtQty, fmtUsd } from "@/lib/format";

interface PositionsPanelProps {
  account: DemoAccount | undefined;
  openPositions: PositionRow[];
  closedPositions: PositionRow[];
  snapshots: SymbolSnapshot[];
  busyCloseId: string | null;
  maxOpenPairs?: number;
  onClose: (id: string) => void;
  onSelectSymbol: (s: string) => void;
}

const REASON_RU: Record<string, string> = {
  signal: "по сигналу",
  manual: "вручную",
  stoploss: "стоп-лосс",
  maxhold: "лимит времени",
};

export function PositionsPanel({
  account,
  openPositions,
  closedPositions,
  snapshots,
  busyCloseId,
  maxOpenPairs,
  onClose,
  onSelectSymbol,
}: PositionsPanelProps) {
  const pnlColor = (v: number | null | undefined) =>
    v === null || v === undefined ? "text-muted-foreground" : v >= 0 ? "text-emerald-400" : "text-rose-400";

  return (
    <div className="flex flex-col gap-4">
      {/* ── Stats ── */}
      <Card className="panel-glow">
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Демо-счёт</CardTitle>
        </CardHeader>
        <CardContent>
          {account ? (
            <>
              <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
                <span className="text-muted-foreground">Эквити</span>
                <span className="num text-right font-semibold text-base">
                  ${fmtUsd(account.equityUsdt)}
                </span>
                <span className="text-muted-foreground">Баланс (реализованный)</span>
                <span className="num text-right">${fmtUsd(account.balanceUsdt)}</span>
                <span className="text-muted-foreground">Маржа в позициях</span>
                <span className="num text-right">${fmtUsd(account.marginLockedUsdt)}</span>
                <span className="text-muted-foreground">Свободная маржа</span>
                <span className={`num text-right ${account.freeMarginUsdt < 0 ? "text-amber-400" : ""}`}>
                  ${fmtUsd(account.freeMarginUsdt)}
                </span>
                <span className="text-muted-foreground">Нереализованный PnL</span>
                <span className={`num text-right ${pnlColor(account.unrealizedPnlUsdt)}`}>
                  {fmtUsd(account.unrealizedPnlUsdt)} $
                </span>
                <Separator className="col-span-2 my-0.5" />
                <span className="text-muted-foreground">Реализованный net PnL</span>
                <span className={`num text-right font-medium ${pnlColor(account.realizedNetPnlUsdt)}`}>
                  {account.realizedNetPnlUsdt >= 0 ? "+" : ""}
                  {fmtUsd(account.realizedNetPnlUsdt)} $
                </span>
                <span className="text-muted-foreground">Комиссии уплачено</span>
                <span className="num text-right text-muted-foreground">
                  −{fmtUsd(account.feesPaidUsdt)} $
                </span>
                <span className="text-muted-foreground">Циклов закрыто</span>
                <span className="num text-right">
                  {account.tradesClosed}
                  {account.openCount ? <span className="text-muted-foreground"> · {account.openCount} откр.</span> : null}
                </span>
                <span className="text-muted-foreground">Winrate / возврат</span>
                <span className="num text-right">
                  {account.winratePct !== null ? `${account.winratePct}%` : "—"}{" "}
                  <span className={pnlColor(account.returnPct)}>
                    / {account.returnPct !== null ? fmtPct(account.returnPct, 2) : "—"}
                  </span>
                </span>
              </div>
              {account.freeMarginUsdt < 0 ? (
                <p className="mt-2 text-[11px] text-amber-400">
                  Свободная маржа в минусе — объёмы нереалистичны для такого баланса.
                </p>
              ) : null}
            </>
          ) : (
            <div className="h-24 rounded-md bg-muted/60 animate-pulse" />
          )}
        </CardContent>
      </Card>

      {/* ── Open positions ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">
            Открытые позиции{" "}
            {openPositions.length ? (
              <Badge variant="secondary" className="ml-1 num">{openPositions.length}</Badge>
            ) : null}
          </CardTitle>
          {maxOpenPairs ? (
            <p className="text-[11px] text-muted-foreground mt-0.5">
              слоты пар: {openPositions.length}/{maxOpenPairs} · биржевых позиций: {openPositions.length * 2}/{maxOpenPairs * 2} (1 пара = лонг + шорт)
            </p>
          ) : null}
        </CardHeader>
        <CardContent className="space-y-2">
          {openPositions.length === 0 ? (
            <p className="text-xs text-muted-foreground py-1">
              Пока пусто — бот ждёт расхождения ≥ порога входа.
            </p>
          ) : (
            openPositions.map((p) => {
              const snap = snapshots.find((s) => s.symbol === p.symbol);
              const pos = snap?.position;
              return (
                <div key={p.id} className="rounded-md border border-border p-2.5 space-y-1.5">
                  <div className="flex items-center justify-between">
                    <button
                      className="text-sm font-semibold num hover:underline"
                      onClick={() => onSelectSymbol(p.symbol)}
                    >
                      {p.symbol}
                    </button>
                    <Button
                      size="sm"
                      variant="ghost"
                      className="h-6 px-2 text-xs text-muted-foreground hover:text-destructive"
                      onClick={() => onClose(p.id)}
                      disabled={busyCloseId === p.id}
                    >
                      {busyCloseId === p.id ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <X className="h-3 w-3" />
                      )}
                      закрыть
                    </Button>
                  </div>
                  <p className="text-[11px] text-muted-foreground">
                    <span className="text-emerald-400">лонг {p.venueLong}</span> @ {fmtPx(p.entryLongPrice)} ·{" "}
                    <span className="text-rose-400">шорт {p.venueShort}</span> @ {fmtPx(p.entryShortPrice)} ·{" "}
                    {fmtQty(p.qtyBase)} шт · {p.tradeUsd}$ × {p.leverage ? `${p.leverage}x` : "1x"} · вход {fmtPct(p.entrySpreadPct)}
                  </p>
                  <div className="flex items-center justify-between text-xs">
                    <span className="text-muted-foreground">
                      PnL (по текущим стаканам){pos ? ` · ${pos.holdMinutes} мин` : ""}
                    </span>
                    <span className={`num font-medium ${pnlColor(pos ? pos.unrealizedPnlUsd : null)}`}>
                      {pos ? `${pos.unrealizedPnlUsd >= 0 ? "+" : ""}${fmtUsd(pos.unrealizedPnlUsd)} $` : "…"}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </CardContent>
      </Card>

      {/* ── History ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">История циклов</CardTitle>
        </CardHeader>
        <CardContent>
          {closedPositions.length === 0 ? (
            <p className="text-xs text-muted-foreground py-1">Закрытых циклов ещё нет.</p>
          ) : (
            <div className="terminal-scroll max-h-80 overflow-y-auto space-y-1.5 pr-1">
              {closedPositions.map((p) => (
                <div key={p.id} className="rounded-md border border-border/70 px-2.5 py-2 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold num">{p.symbol}</span>
                    <span className={`num font-medium ${pnlColor(p.netPnlUsd)}`}>
                      {p.netPnlUsd !== null ? `${p.netPnlUsd >= 0 ? "+" : ""}${fmtUsd(p.netPnlUsd)} $` : "—"}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-muted-foreground mt-0.5">
                    <span>
                      {p.venueLong} ↔ {p.venueShort} · {fmtQty(p.qtyBase)} шт
                    </span>
                    <span>
                      {fmtDateTime(p.closedAt)} · {REASON_RU[p.closeReason ?? ""] ?? p.closeReason}
                    </span>
                  </div>
                  <div className="flex items-center justify-between text-muted-foreground mt-0.5">
                    <span>
                      вход {fmtPct(p.entrySpreadPct)} → выход {fmtPct(p.exitSpreadPct)}
                    </span>
                    <span>
                      gross {p.grossPnlUsd !== null ? fmtUsd(p.grossPnlUsd) : "—"} $ · комиссии{" "}
                      {p.feesOpenUsd + (p.feesCloseUsd ?? 0) !== 0
                        ? `−${fmtUsd(p.feesOpenUsd + (p.feesCloseUsd ?? 0))} $`
                        : "—"}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}
