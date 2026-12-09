"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Radio, RefreshCcw, TerminalSquare } from "lucide-react";
import { toast } from "sonner";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { Monitor, type ChartMarker, type ChartPoint } from "./monitor";
import { ScreenerPanel } from "./screener-panel";
import { SettingsPanel } from "./settings-panel";
import { PositionsPanel } from "./positions-panel";
import { ExportConfigDialog } from "./export-dialog";
import { ConnectionsDialog } from "./connections-dialog";
import { HelpDialog } from "./help-dialog";
import { liveQuotes, useLiveQuotes } from "@/lib/quotes-ws";
import { computeEntrySignal, computeExitSignal, decideEntry } from "@/lib/signal";
import type {
  PositionRow,
  StateResponse,
  SymbolSnapshot,
  TerminalSettings,
  TickResponse,
} from "@/lib/terminal-types";

const DEFAULT_POLL_MS = 3000;
const MAX_CHART = 400;
const SCREENER_MAX = 120; // точек истории на монету в скринере

function midOf(b?: { bid: number; ask: number }): number | undefined {
  return b ? (b.bid + b.ask) / 2 : undefined;
}

export function Terminal() {
  const [settings, setSettings] = useState<TerminalSettings | null>(null);
  const [snapshots, setSnapshots] = useState<SymbolSnapshot[]>([]);
  const [account, setAccount] = useState<TickResponse["account"] | null>(null);
  const [openPositions, setOpenPositions] = useState<PositionRow[]>([]);
  const [closedPositions, setClosedPositions] = useState<PositionRow[]>([]);
  const [activeSymbol, setActiveSymbol] = useState<string>("");
  const [chart, setChart] = useState<ChartPoint[]>([]);
  // истории по ВСЕМ монетам для спарклайнов скринера (сэмплы из БД + живые тики)
  const [histories, setHistories] = useState<Record<string, ChartPoint[]>>({});
  const [lastTickMs, setLastTickMs] = useState<number | null>(null);
  const [busyOpen, setBusyOpen] = useState(false);
  const [busyClose, setBusyClose] = useState(false);
  const [busyCloseId, setBusyCloseId] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const [pollMs, setPollMs] = useState(DEFAULT_POLL_MS);
  const [paused, setPaused] = useState(false);

  // refs for the polling loop
  const activeSymbolRef = useRef("");
  const busyRef = useRef(false);
  const seenActions = useRef<Set<string>>(new Set());
  const openCountRef = useRef(0);

  activeSymbolRef.current = activeSymbol;
  openCountRef.current = openPositions.length;

  // ── live WS quotes (quotes-ws mini-service) ──
  const liveVenues = useMemo(
    () => (settings ? [settings.venueA, settings.venueB] : []),
    [settings]
  );
  const liveBases = useMemo(
    () => [...new Set([...(settings?.symbols ?? []), ...openPositions.map((p) => p.symbol)])],
    [settings, openPositions]
  );
  const liveVersion = useLiveQuotes(liveVenues, liveBases);

  // Живой оверлей: сигнал по WS-стаканам (та же математика, что и на сервере),
  // позиция/action наследуются от последнего серверного тика. Пока WS-стакана
  // нет (биржа не поддерживается / сервис лежит) — показывается REST-снапшот.
  const liveOverlay = useMemo(() => {
    const out: Record<string, SymbolSnapshot> = {};
    if (!settings) return out;
    const venueA = settings.venueA;
    const venueB = settings.venueB;
    for (const base of liveBases) {
      const ea = liveQuotes.bookFor(venueA, base);
      const eb = liveQuotes.bookFor(venueB, base);
      if (!ea || !eb) continue;
      const sigFull = computeEntrySignal(ea.book, eb.book, venueA, venueB, {
        tradeUsd: settings.tradeUsdPerPair,
        feeA: settings.feeA,
        feeB: settings.feeB,
        slippageBufferPct: settings.slippageBufferPct,
        fundingBufferPct: settings.fundingBufferPct,
      });
      if (!sigFull.ok) continue;
      const prev = snapshots.find((s) => s.symbol === base);
      const snap: SymbolSnapshot = {
        symbol: base,
        ok: true,
        venueA,
        venueB,
        quoteSource: "ws",
        bookA: { bid: ea.book.bids[0][0], ask: ea.book.asks[0][0] },
        bookB: { bid: eb.book.bids[0][0], ask: eb.book.asks[0][0] },
        sig: {
          longVenue: sigFull.longVenue,
          shortVenue: sigFull.shortVenue,
          grossEntrySpreadPct: sigFull.grossEntrySpreadPct,
          netEdgePct: sigFull.netEdgePct,
          roundtripFeePct: sigFull.roundtripFeePct,
          depthShortfall: sigFull.depthShortfall,
          qtyBaseTarget: sigFull.qtyBaseTarget,
          longEntryPrice: sigFull.longEntryPrice,
          shortEntryPrice: sigFull.shortEntryPrice,
          longWorstPrice: sigFull.longWorstPrice,
          shortWorstPrice: sigFull.shortWorstPrice,
        },
        entry: decideEntry(sigFull, settings.entryThresholdPct),
        position: prev?.position,
        action: prev?.action,
      };
      // живой выход/PnL по открытой позиции (та же математика, что в tick())
      const row = openPositions.find(
        (p) =>
          p.symbol === base &&
          ((p.venueLong === venueA && p.venueShort === venueB) ||
            (p.venueLong === venueB && p.venueShort === venueA))
      );
      if (row) {
        const bookLong = row.venueLong === venueA ? ea.book : eb.book;
        const bookShort = row.venueLong === venueA ? eb.book : ea.book;
        const exit = computeExitSignal(
          { qtyBase: row.qtyBase, entrySpreadPct: row.entrySpreadPct },
          bookLong,
          bookShort
        );
        if (exit.ok) {
          // комиссии закрытия — по ставкам, ЗАФИКСИРОВАННЫМ на позиции при
          // открытии (паритет с engine.closeFeesForPosition): смена бирж или
          // комиссий в настройках не искажает нереализованный PnL. null —
          // позиции старого формата: запасной вариант из текущих настроек
          const feeLong = (row.feeLongPct ?? (row.venueLong === venueA ? settings.feeA : settings.feeB)) / 100;
          const feeShort = (row.feeShortPct ?? (row.venueShort === venueA ? settings.feeA : settings.feeB)) / 100;
          const feesClose =
            row.qtyBase * exit.longExitPrice * feeLong +
            row.qtyBase * exit.shortExitPrice * feeShort;
          const unrl =
            row.qtyBase * (exit.longExitPrice - row.entryLongPrice) +
            row.qtyBase * (row.entryShortPrice - exit.shortExitPrice) -
            row.feesOpenUsd -
            feesClose;
          const holdMinutes = (Date.now() - new Date(row.openedAt).getTime()) / 60000;
          // Stop-loss по исполняемому EXIT-спреду позиции (паритет с engine.ts):
          // входной сигнал новой сделки — не то же самое, что цена закрытия позиции.
          const stopHit =
            settings.stopLossWidenPct > 0 &&
            exit.exitSpreadPct >= row.entrySpreadPct + settings.stopLossWidenPct;
          const holdHit = settings.maxHoldMinutes > 0 && holdMinutes >= settings.maxHoldMinutes;
          const exitNow = exit.exitSpreadPct <= settings.exitThresholdPct;
          // PnL% от залога позиции с её плечом (паритет с engine.tick)
          const posMargin = Math.max(1e-9, (2 * row.tradeUsd) / Math.max(1, row.leverage || 1));
          snap.position = {
            id: row.id,
            openedAt: row.openedAt,
            holdMinutes: Math.round(holdMinutes * 10) / 10,
            entrySpreadPct: row.entrySpreadPct,
            entryNetEdgePct: row.entryNetEdgePct,
            unrealizedPnlUsd: unrl,
            unrealizedPct: Math.round((unrl / posMargin) * 1e6) / 1e6,
            exitSpreadPct: exit.exitSpreadPct,
            exit: exitNow || stopHit || holdHit,
            longExitPrice: exit.longExitPrice,
            shortExitPrice: exit.shortExitPrice,
          };
        }
      }
      out[base] = snap;
    }
    return out;
  }, [liveVersion, settings, snapshots, openPositions, liveBases]);

  // возраст котировок активной пары (для бейджа WS в мониторе)
  const wsFeedAgeMs = useMemo(() => {
    const sym = activeSymbol || liveBases[0];
    if (!settings || !sym) return null;
    const ea = liveQuotes.bookFor(settings.venueA, sym);
    const eb = liveQuotes.bookFor(settings.venueB, sym);
    if (!ea || !eb) return null;
    const now = Date.now();
    return Math.max(now - ea.localMs, now - eb.localMs);
  }, [liveVersion, settings, activeSymbol, liveBases]);

  // ── initial state load ──
  const loadState = useCallback(async (selectFirst = false) => {
    try {
      // запрашиваем сэмплы ИМЕННО активной монеты (без параметра сервер отдаёт первую из списка)
      const sym = activeSymbolRef.current;
      const res = await fetch(`/api/state${sym ? `?symbol=${encodeURIComponent(sym)}` : ""}`);
      if (!res.ok) throw new Error("state failed");
      const j = (await res.json()) as StateResponse;
      setSettings(j.settings);
      setAccount(j.account);
      setOpenPositions(j.openPositions);
      setClosedPositions(j.closedPositions);
      if (selectFirst && !activeSymbolRef.current && j.symbols.length) {
        setActiveSymbol(j.symbols[0]);
      }
      // подсадка истории: активный график — только когда он пуст (после загрузки/сброса);
      // истории скринера обновляются по всем монетам из сэмплов БД
      const pts: ChartPoint[] = j.samples
        .filter((s) => s.symbol === (sym || j.symbols[0]))
        .map((s) => ({
          t: new Date(s.createdAt).getTime(),
          gross: s.entrySpreadPct,
          net: s.netEdgePct,
          pxA: s.midA ?? undefined,
          pxB: s.midB ?? undefined,
        }));
      if (pts.length) setChart((prev) => (prev.length ? prev : pts.slice(-MAX_CHART)));
      const grouped: Record<string, ChartPoint[]> = {};
      for (const s of j.samples) {
        (grouped[s.symbol] ??= []).push({
          t: new Date(s.createdAt).getTime(),
          gross: s.entrySpreadPct,
          net: s.netEdgePct,
          pxA: s.midA ?? undefined,
          pxB: s.midB ?? undefined,
        });
      }
      setHistories((prev) => {
        const next = { ...prev };
        for (const [k, v] of Object.entries(grouped)) {
          next[k] = v.slice(-SCREENER_MAX);
        }
        return next;
      });
      return j;
    } catch {
      return null;
    }
  }, []);

  useEffect(() => {
    loadState(true);
  }, [loadState]);

  // ── переключение рабочей монеты: сброс графика + подсадка истории из БД ──
  const selectSymbol = useCallback(async (sym: string) => {
    if (sym === activeSymbolRef.current) return;
    activeSymbolRef.current = sym;
    setActiveSymbol(sym);
    setChart([]);
    try {
      const res = await fetch(`/api/state?symbol=${encodeURIComponent(sym)}`);
      if (!res.ok) return;
      const j = (await res.json()) as StateResponse;
      const pts: ChartPoint[] = j.samples
        .filter((s) => s.symbol === sym)
        .map((s) => ({
          t: new Date(s.createdAt).getTime(),
          gross: s.entrySpreadPct,
          net: s.netEdgePct,
          pxA: s.midA ?? undefined,
          pxB: s.midB ?? undefined,
        }));
      if (pts.length) setChart(pts.slice(-MAX_CHART));
    } catch {
      /* нет истории — график начнётся со следующего тика */
    }
  }, []);

  // ── polling tick ──
  useEffect(() => {
    let stopped = false;

    const run = async () => {
      if (paused || busyRef.current || document.hidden) return;
      busyRef.current = true;
      try {
        const res = await fetch("/api/tick", {
          method: "POST",
          headers: { "content-type": "application/json" },
          body: JSON.stringify({ activeSymbol: activeSymbolRef.current || undefined }),
        });
        if (!res.ok) return;
        const j = (await res.json()) as TickResponse;
        if (stopped) return;
        setSettings(j.settings);
        setSnapshots(j.snapshots);
        setAccount(j.account);
        setLastTickMs(j.serverTimeMs);

        // движок сам открыл/закрыл позицию на тике → сразу подтягиваем список
        // позиций и счёт, не дожидаясь 15-секундного refresh
        if (j.account.openCount !== openCountRef.current) {
          openCountRef.current = j.account.openCount;
          void loadState();
        }

        // живые точки: активный график + истории скринера по ВСЕМ монетам
        const sym = activeSymbolRef.current || j.settings.symbols[0];
        const snap = j.snapshots.find((s) => s.symbol === sym);
        if (snap?.ok && snap.sig) {
          setChart((prev) => {
            const next = [
              ...prev,
              {
                t: j.serverTimeMs,
                gross: snap.sig!.grossEntrySpreadPct,
                net: snap.sig!.netEdgePct,
                pxA: midOf(snap.bookA),
                pxB: midOf(snap.bookB),
              },
            ];
            return next.slice(-MAX_CHART);
          });
        }
        setHistories((prev) => {
          let changed = false;
          const next = { ...prev };
          for (const s of j.snapshots) {
            if (!s.ok || !s.sig) continue;
            const arr = next[s.symbol] ? [...next[s.symbol]] : [];
            arr.push({
              t: j.serverTimeMs,
              gross: s.sig.grossEntrySpreadPct,
              net: s.sig.netEdgePct,
              pxA: midOf(s.bookA),
              pxB: midOf(s.bookB),
            });
            next[s.symbol] = arr.slice(-SCREENER_MAX);
            changed = true;
          }
          return changed ? next : prev;
        });

        // toast engine actions (dedup by text+minute)
        for (const s of j.snapshots) {
          if (!s.action) continue;
          const key = `${s.action}@${Math.floor(Date.now() / 60000)}`;
          if (seenActions.current.has(key)) continue;
          seenActions.current.add(key);
          if (seenActions.current.size > 200) seenActions.current.clear();
          if (s.action.startsWith("Открыто")) toast.success(`${s.symbol}: ${s.action}`);
          else if (s.action.startsWith("Закрыто по сигналу")) toast.info(`${s.symbol}: ${s.action}`);
          else if (s.action.startsWith("Аварийное")) toast.warning(`${s.symbol}: ${s.action}`);
          else toast.message(`${s.symbol}: ${s.action}`);
        }
      } catch {
        /* network hiccup — next tick will retry */
      } finally {
        busyRef.current = false;
      }
    };

    run();
    const id = setInterval(run, pollMs);
    // refresh positions history every ~15 s alongside the tick loop
    const stateId = setInterval(() => {
      if (!paused && !document.hidden) loadState();
    }, 15000);
    return () => {
      stopped = true;
      clearInterval(id);
      clearInterval(stateId);
    };
  }, [loadState, pollMs, paused]);

  // ── WS-поток: точки графиков ~1 Гц (между серверными тиками) ──
  const lastWsPush = useRef(0);
  useEffect(() => {
    if (!settings || paused || document.hidden) return;
    const now = Date.now();
    if (now - lastWsPush.current < 1000) return;
    lastWsPush.current = now;
    const sym = activeSymbolRef.current || settings.symbols[0];
    const o = liveOverlay[sym];
    if (o?.ok && o.sig) {
      setChart((prev) =>
        [
          ...prev,
          {
            t: now,
            gross: o.sig!.grossEntrySpreadPct,
            net: o.sig!.netEdgePct,
            pxA: midOf(o.bookA),
            pxB: midOf(o.bookB),
          },
        ].slice(-MAX_CHART)
      );
    }
    setHistories((prev) => {
      let changed = false;
      const next = { ...prev };
      for (const [base, s] of Object.entries(liveOverlay)) {
        if (!s.ok || !s.sig) continue;
        const arr = next[base] ? [...next[base]] : [];
        arr.push({
          t: now,
          gross: s.sig.grossEntrySpreadPct,
          net: s.sig.netEdgePct,
          pxA: midOf(s.bookA),
          pxB: midOf(s.bookB),
        });
        next[base] = arr.slice(-SCREENER_MAX);
        changed = true;
      }
      return changed ? next : prev;
    });
  }, [liveVersion, liveOverlay, settings, paused]);

  // ── маркеры входа/выхода позиций по активной монете (для графиков) ──
  const chartMarkers = useMemo<ChartMarker[]>(() => {
    const sym = activeSymbol;
    if (!sym) return [];
    const out: ChartMarker[] = [];
    for (const p of openPositions) {
      if (p.symbol === sym) {
        out.push({ t: new Date(p.openedAt).getTime(), label: "вход", color: "#34d399" });
      }
    }
    for (const p of closedPositions.slice(0, 12)) {
      if (p.symbol === sym && p.closedAt) {
        out.push({ t: new Date(p.closedAt).getTime(), label: "выход", color: "#fbbf24" });
      }
    }
    return out.sort((a, b) => a.t - b.t);
  }, [openPositions, closedPositions, activeSymbol]);

  // ── активную монету убрали из watchlist → переключаемся на первую доступную ──
  useEffect(() => {
    if (!settings || !activeSymbol) return;
    if (!settings.symbols.includes(activeSymbol) && settings.symbols.length) {
      selectSymbol(settings.symbols[0]);
    }
  }, [settings, activeSymbol, selectSymbol]);

  // ── actions ──
  const openSpread = async (symbol?: string) => {
    const sym = symbol ?? activeSymbol;
    setBusyOpen(true);
    try {
      const res = await fetch("/api/positions/open", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ symbol: sym }),
      });
      const j = await res.json();
      if (j.ok) {
        toast.success(`${sym}: спред открыт (2 ноги, VWAP по стакану)`);
        if (j.warning) toast.warning(j.warning);
        void loadState(); // сразу обновить список позиций/счёт, не ждать 15 с
      } else {
        toast.error(j.reason ?? "Не удалось открыть");
      }
    } catch {
      toast.error("Сетевая ошибка");
    } finally {
      setBusyOpen(false);
    }
  };

  const closeSpread = async (positionId?: string, symbol?: string) => {
    const id = positionId ?? snapshots.find((s) => s.symbol === (symbol ?? activeSymbol))?.position?.id;
    if (!id) {
      toast.error("Открытая позиция не найдена");
      return;
    }
    if (positionId) setBusyCloseId(positionId);
    else setBusyClose(true);
    try {
      const res = await fetch("/api/positions/close", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ id, reason: "manual" }),
      });
      const j = await res.json();
      if (j.ok) {
        toast.success("Спред закрыт, цикл записан в историю");
        if (j.warning) toast.warning(j.warning);
        void loadState(); // сразу убрать позицию из открытых
      } else {
        toast.error(j.reason ?? "Не удалось закрыть");
      }
    } catch {
      toast.error("Сетевая ошибка");
    } finally {
      setBusyCloseId(null);
      setBusyClose(false);
    }
  };

  // быстрое изменение объёма/плеча из монитора — сохраняется сразу
  const quickSettings = async (patch: { tradeUsdPerPair?: number; leverage?: number }) => {
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(patch),
      });
      const j = await res.json();
      if (!res.ok || !j.ok) throw new Error(j.error ?? "не сохранено");
      setSettings(j.settings);
      toast.success("Размер/плечо применены");
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Не удалось применить");
    }
  };

  const switchMode = async (mode: "demo" | "real") => {
    try {
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      const j = await res.json();
      if (!res.ok || !j.ok) throw new Error(j.error ?? "switch failed");
      setSettings((prev) => (prev ? { ...prev, mode } : prev));
      toast.success(
        mode === "demo"
          ? "Демо-режим: бумажная торговля по реальным стаканам"
          : "Режим real: исполнение передаётся локальному CLI-боту"
      );
    } catch {
      toast.error("Не удалось переключить режим");
    }
  };

  const resetDemo = async () => {
    setResetting(true);
    try {
      const res = await fetch("/api/reset", { method: "POST" });
      const j = await res.json();
      if (!j.ok) throw new Error(j.error ?? "reset failed");
      setChart([]);
      setHistories({});
      seenActions.current.clear();
      await loadState();
      toast.success(
        `Демо сброшено: удалено ${j.deletedPositions} поз., история стартует с баланса $${fmtBalance(settings?.demoStartingBalanceUsdt ?? 10000)}`
      );
    } catch {
      toast.error("Не удалось сбросить демо");
    } finally {
      setResetting(false);
    }
  };

  const mode = (settings?.mode ?? "demo") as "demo" | "real";

  // merged: живые WS-снапшоты перекрывают REST-снапшоты тика
  const mergedSnapshots = useMemo(() => {
    const out: SymbolSnapshot[] = [];
    const seen = new Set<string>();
    for (const s of snapshots) {
      out.push(liveOverlay[s.symbol] ?? s);
      seen.add(s.symbol);
    }
    for (const [base, s] of Object.entries(liveOverlay)) {
      if (!seen.has(base)) out.push(s);
    }
    return out;
  }, [snapshots, liveOverlay]);

  return (
    <div className="min-h-screen flex flex-col">
      {/* ── Header ── */}
      <header className="sticky top-0 z-40 border-b border-border bg-background/90 backdrop-blur">
        <div className="mx-auto max-w-[1600px] px-4 py-2.5 flex flex-wrap items-center gap-3">
          <div className="flex items-center gap-2 min-w-0">
            <div className="flex h-8 w-8 items-center justify-center rounded-md bg-primary/15 border border-primary/30">
              <TerminalSquare className="h-4.5 w-4.5 text-primary" />
            </div>
            <div className="min-w-0">
              <h1 className="text-sm font-semibold leading-tight truncate">
                Spread Arb Terminal
              </h1>
              <p className="text-[11px] text-muted-foreground leading-tight">
                спред-конвергенция перпетуалов · funding-arb
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1 ml-auto order-3 sm:order-none w-full sm:w-auto justify-end">
            <HelpDialog mode={mode} />
            <div className="flex rounded-md border border-border overflow-hidden">
              <button
                className={`px-3 py-1.5 text-xs font-medium transition-colors ${
                  mode === "demo" ? "bg-emerald-500/20 text-emerald-300" : "text-muted-foreground hover:bg-accent"
                }`}
                onClick={() => mode !== "demo" && switchMode("demo")}
              >
                ДЕМО
              </button>
              {mode === "real" ? (
                <button
                  className="px-3 py-1.5 text-xs font-medium bg-rose-500/20 text-rose-300"
                  aria-current="true"
                >
                  РЕАЛ
                </button>
              ) : (
                <AlertDialog>
                  <AlertDialogTrigger asChild>
                    <button className="px-3 py-1.5 text-xs font-medium text-muted-foreground hover:bg-accent transition-colors">
                      РЕАЛ
                    </button>
                  </AlertDialogTrigger>
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>Переключиться в режим РЕАЛ?</AlertDialogTitle>
                      <AlertDialogDescription>
                        Веб-терминал продолжит показывать те же сигналы, но сам ордера не
                        отправляет — исполнение выполняет локальный CLI-бот на вашей машине.
                        Пока бот не запущен с вашими ключами, деньги не задействованы. Для
                        запуска: экспортируйте конфиг (кнопка «Конфиг для CLI-бота»), проверьте
                        ключи бирж («Подключения») и следуйте команде из баннера вверху.
                      </AlertDialogDescription>
                    </AlertDialogHeader>
                    <AlertDialogFooter>
                      <AlertDialogCancel>Остаться в демо</AlertDialogCancel>
                      <AlertDialogAction onClick={() => switchMode("real")}>
                        Перейти в РЕАЛ
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              )}
            </div>
            <ExportConfigDialog />
            <ConnectionsDialog settings={settings ?? undefined} mode={mode} />
            <AlertDialog>
              <AlertDialogTrigger asChild>
                <Button variant="outline" size="sm" className="gap-1.5" disabled={resetting}>
                  {resetting ? null : <RefreshCcw className="h-3.5 w-3.5" />}
                  Сброс демо
                </Button>
              </AlertDialogTrigger>
              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>Сбросить демо-счёт?</AlertDialogTitle>
                  <AlertDialogDescription>
                    Будут удалены все демо-позиции и история циклов, баланс вернётся к стартовому.
                    Действие необратимо.
                  </AlertDialogDescription>
                </AlertDialogHeader>
                <AlertDialogFooter>
                  <AlertDialogCancel>Отмена</AlertDialogCancel>
                  <AlertDialogAction onClick={resetDemo}>Сбросить</AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>
          </div>

          <div className="flex items-center gap-2 order-2">
            <Badge
              className={
                mode === "demo"
                  ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40"
                  : "bg-rose-500/15 text-rose-300 border border-rose-500/40 pulse-dot"
              }
            >
              <Radio className="h-3 w-3 mr-1" />
              {mode === "demo" ? "DEMO · виртуальный баланс" : "REAL · через CLI-бота"}
            </Badge>
            <TooltipProvider>
              <Tooltip>
                <TooltipTrigger asChild>
                  <Badge variant="outline" className="num cursor-help">
                    эквити ${account ? fmtBalance(account.equityUsdt) : "—"}
                  </Badge>
                </TooltipTrigger>
                <TooltipContent side="bottom">
                  Эквити — полная стоимость счёта: баланс плюс нереализованный PnL открытых
                  позиций
                </TooltipContent>
              </Tooltip>
            </TooltipProvider>
          </div>
        </div>
      </header>

      {/* ── Live-mode banner ── */}
      {mode === "real" ? (
        <div className="border-b border-rose-500/25 bg-rose-500/10">
          <p className="mx-auto max-w-[1600px] px-4 py-1.5 text-xs text-rose-200">
            Режим real: веб-терминал показывает те же сигналы, но ордера не отправляет. Исполнение —
            локальным CLI-ботом: экспортируйте конфиг (кнопка выше), проверьте ключи бирж (кнопка
            «Подключения») и запустите{" "}
            <code className="bg-rose-500/15 px-1 rounded num">python3 scripts/execution/run_spread_convergence.py --config config.json</code>
            . API-ключи хранятся только на вашей машине.
          </p>
        </div>
      ) : null}

      {/* ── Main grid ── */}
      <main className="mx-auto w-full max-w-[1600px] flex-1 px-4 py-4">
        <div className="grid gap-4 lg:grid-cols-[300px_minmax(0,1fr)] 2xl:grid-cols-[300px_minmax(0,1fr)_360px]">
          <div className="order-2 lg:order-1 min-w-0">
            <SettingsPanel
              settings={settings ?? undefined}
              snapshots={mergedSnapshots}
              activeSymbol={activeSymbol}
              onSelectSymbol={selectSymbol}
              onSaved={() => loadState()}
            />
          </div>
          <div className="order-1 lg:order-2 min-w-0 flex flex-col gap-4">
            <Monitor
              snapshot={liveOverlay[activeSymbol] ?? snapshots.find((s) => s.symbol === activeSymbol) ?? snapshots[0]}
              settings={settings ?? undefined}
              chart={chart}
              markers={chartMarkers}
              busyOpen={busyOpen}
              busyClose={busyClose}
              onOpen={() => openSpread()}
              onClose={() => closeSpread()}
              lastTickMs={lastTickMs}
              paused={paused}
              onTogglePause={() => setPaused((p) => !p)}
              pollMs={pollMs}
              onPollMsChange={setPollMs}
              wsFeedAgeMs={wsFeedAgeMs}
              onQuickSettings={quickSettings}
            />
            <ScreenerPanel
              settings={settings ?? undefined}
              snapshots={mergedSnapshots}
              histories={histories}
              activeSymbol={activeSymbol}
              onSelectSymbol={selectSymbol}
            />
          </div>
          <div className="order-3 min-w-0 2xl:block lg:col-span-2 2xl:col-span-1">
            <PositionsPanel
              account={account ?? undefined}
              openPositions={openPositions}
              closedPositions={closedPositions}
              snapshots={mergedSnapshots}
              busyCloseId={busyCloseId}
              maxOpenPairs={settings?.maxOpenPairs}
              onClose={(id) => closeSpread(id)}
              onSelectSymbol={selectSymbol}
            />
          </div>
        </div>
      </main>

      {/* ── Footer ── */}
      <footer className="mt-auto border-t border-border">
        <div className="mx-auto max-w-[1600px] px-4 py-2.5 flex flex-wrap items-center justify-between gap-2 text-[11px] text-muted-foreground">
          <span>
            Демо: сделки симулируются по реальным ценам обеих бирж — с комиссиями и глубиной
            стакана (VWAP, средняя цена объёма). Обновление каждые {Math.round(pollMs / 1000)} с,
            пока открыта вкладка; при скрытой или закрытой вкладке тики продолжает делать
            сервер — авто-торговля не останавливается. Непонятный термин — наведите на подпись
            со ⓘ; общая справка — кнопка «Как это работает» в шапке.
          </span>
          <span className="num">
            {paused ? "ПАУЗА · " : ""}сигналы считаются по исполняемым ценам ask/bid, а не по
            last/mark — выгода не завышается
          </span>
        </div>
      </footer>
    </div>
  );
}

function fmtBalance(v: number): string {
  return v.toLocaleString("ru-RU", { maximumFractionDigits: 0 });
}
