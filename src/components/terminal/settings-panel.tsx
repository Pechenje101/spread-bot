"use client";

import { useEffect, useRef, useState } from "react";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from "@/components/ui/collapsible";
import { ChevronDown, Loader2, Plus, Save, Settings2, X } from "lucide-react";
import { toast } from "sonner";
import type { SymbolSnapshot, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, VENUE_IDS, type VenueId } from "@/lib/venues";
import { SymbolsDialog } from "./symbols-dialog";
import { NumField } from "./num-field";
import { Hint } from "./hint";

const MAX_SYMBOLS = 8;

interface SettingsPanelProps {
  settings: TerminalSettings | undefined;
  snapshots: SymbolSnapshot[];
  activeSymbol: string;
  onSelectSymbol: (s: string) => void;
  onSaved: () => void;
}

/** Числовое поле с локальным текстовым буфером — см. num-field.tsx. */

export function SettingsPanel({
  settings,
  snapshots,
  activeSymbol,
  onSelectSymbol,
  onSaved,
}: SettingsPanelProps) {
  const [draft, setDraft] = useState<TerminalSettings | null>(null);
  const [newSymbol, setNewSymbol] = useState("");
  const [saving, setSaving] = useState(false);
  // пользователь правил поля панели и ещё не жмякнул «Сохранить» —
  // пока dirty, серверные изменения НЕ затирают локальный черновик
  const dirtyRef = useRef(false);

  useEffect(() => {
    if (settings && !draft) setDraft({ ...settings });
  }, [settings, draft]);

  // серверные настройки изменились ВНЕ панели (quick-контрол в мониторе,
  // другой таб): при чистом черновике следуем за сервером целиком,
  // при dirty подтягиваем только mode (иначе полное сохранение молча
  // откатило бы режим/правки к устаревшим значениям)
  useEffect(() => {
    if (!settings) return;
    const incoming = settings;
    setDraft((prev) => {
      if (!prev) return { ...incoming };
      if (dirtyRef.current) {
        return prev.mode === incoming.mode ? prev : { ...prev, mode: incoming.mode };
      }
      return JSON.stringify(prev) === JSON.stringify(incoming) ? prev : { ...incoming };
    });
  }, [settings]);

  if (!draft) {
    return (
      <Card>
        <CardContent className="p-4 space-y-3">
          <Skeleton />
          <Skeleton />
          <Skeleton />
        </CardContent>
      </Card>
    );
  }

  const set = (patch: Partial<TerminalSettings>) => {
    dirtyRef.current = true;
    setDraft({ ...draft, ...patch });
  };

  const save = async (patch?: Partial<TerminalSettings>) => {
    setSaving(true);
    try {
      const body = patch ?? draft;
      const res = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(body),
      });
      const j = await res.json();
      if (!res.ok || !j.ok) throw new Error(j.error ?? "не сохранено");
      dirtyRef.current = false; // сервер теперь = черновику
      setDraft((prev) => (prev ? { ...prev, ...(patch ?? j.settings) } : prev));
      toast.success("Настройки сохранены");
      onSaved();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Ошибка сохранения");
    } finally {
      setSaving(false);
    }
  };

  const addSymbol = async (raw?: string) => {
    const s = (raw ?? newSymbol).toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim();
    if (!/^[A-Z0-9]{1,12}$/.test(s)) {
      toast.error("Тикер: только латиница/цифры, например SOL или ERA");
      return;
    }
    if (draft.symbols.includes(s)) {
      toast.info(`${s} уже в списке`);
      setNewSymbol("");
      return;
    }
    if (draft.symbols.length >= MAX_SYMBOLS) {
      toast.error(`Максимум ${MAX_SYMBOLS} монет в списке`);
      return;
    }
    setNewSymbol("");
    await save({ symbols: [...draft.symbols, s] });
  };

  const removeSymbol = async (s: string) => {
    await save({ symbols: draft.symbols.filter((x) => x !== s) });
  };

  const venueSelect = (key: "venueA" | "venueB", label: string) => (
    <div className="space-y-1">
      <Label className="text-xs text-muted-foreground">{label}</Label>
      <Select
        value={draft[key]}
        onValueChange={(v) => {
          const feeKey = key === "venueA" ? "feeA" : "feeB";
          set({ [key]: v, [feeKey]: VENUES[v as VenueId].defaultFeePct } as Partial<TerminalSettings>);
        }}
      >
        <SelectTrigger className="h-8">
          <SelectValue />
        </SelectTrigger>
        <SelectContent>
          {VENUE_IDS.map((id) => (
            <SelectItem key={id} value={id}>
              {VENUES[id].name}
              <span className="ml-1.5 text-xs text-muted-foreground">({VENUES[id].quote})</span>
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    </div>
  );

  const marginPerPair = (2 * draft.tradeUsdPerPair) / Math.max(1, draft.leverage);
  const maxLegs = draft.maxOpenPairs * 2;

  return (
    <div className="flex flex-col gap-4">
      {/* ── Watchlist ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium inline-flex items-center gap-1.5">
            Монеты для наблюдения
            <Hint text="Список монет, за которыми следит скринер. Клик по монете — показать её в мониторе; цифра рядом — текущая чистая выгода в %." />
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-2">
          <div className="flex flex-wrap gap-1.5">
            {(draft.symbols.length ? draft.symbols : settings?.symbols ?? []).map((s) => {
              const snap = snapshots.find((x) => x.symbol === s);
              const badge = snap?.ok && snap.sig
                ? snap.entry
                  ? "bg-emerald-500/15 text-emerald-300 border-emerald-500/40"
                  : "bg-muted text-muted-foreground border-border"
                : "bg-muted text-muted-foreground/60 border-border";
              return (
                <span key={s} className="inline-flex items-center rounded-md border border-border overflow-hidden">
                  <button
                    className={`px-2 py-1 text-xs num hover:bg-accent transition-colors ${activeSymbol === s ? "bg-accent" : ""}`}
                    onClick={() => onSelectSymbol(s)}
                  >
                    {s}
                    {snap?.ok && snap.sig ? (
                      <span className={`ml-1.5 ${snap.entry ? "text-emerald-300" : "text-muted-foreground"}`}>
                        {snap.sig.netEdgePct >= 0 ? "+" : ""}
                        {snap.sig.netEdgePct.toFixed(2)}%
                      </span>
                    ) : null}
                  </button>
                  <button
                    className="px-1 py-1 text-muted-foreground hover:text-destructive transition-colors"
                    aria-label={`Убрать ${s}`}
                    onClick={() => removeSymbol(s)}
                  >
                    <X className="h-3 w-3" />
                  </button>
                </span>
              );
            })}
          </div>
          <div className="flex gap-1.5">
            <Input
              placeholder="Добавить тикер, напр. SOL"
              value={newSymbol}
              onChange={(e) => setNewSymbol(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && addSymbol()}
              className="h-8 text-xs uppercase"
            />
            <Button size="sm" variant="secondary" className="h-8 px-2.5" onClick={() => addSymbol()}>
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>
          <SymbolsDialog settings={settings} onAdd={(s) => addSymbol(s)} />
          <p className="text-[11px] text-muted-foreground">
            Торговля — по одной паре на монету, одновременно не более {draft.maxOpenPairs} пар. Остальные монеты списка просто мониторятся.
          </p>
        </CardContent>
      </Card>

      {/* ── Venues & fees ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium inline-flex items-center gap-1.5">
            Биржи и комиссии
            <Hint text="Две биржи, между которыми ищется расхождение цен. Какая из них сейчас «дешёвая», а какая «дорогая», терминал определяет сам на каждом обновлении." />
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            {venueSelect("venueA", "Биржа A")}
            {venueSelect("venueB", "Биржа B")}
          </div>
          <div className="grid grid-cols-2 gap-2">
            <NumField
              id="feeA"
              label="Комиссия taker, A"
              tooltip="Taker — комиссия за немедленное исполнение market-ордером. Обе ноги спреда исполняются как taker, поэтому комиссия платится на входе и на выходе каждой ноги."
              value={draft.feeA}
              onCommit={(n) => set({ feeA: n })}
              step="0.005"
              suffix="%"
            />
            <NumField
              id="feeB"
              label="Комиссия taker, B"
              tooltip="Taker — комиссия за немедленное исполнение market-ордером. Значение по умолчанию подставится при смене биржи — поправьте под свой тариф."
              value={draft.feeB}
              onCommit={(n) => set({ feeB: n })}
              step="0.005"
              suffix="%"
            />
          </div>
          <p className="text-[11px] text-muted-foreground">
            Комиссия подставится из дефолта при смене биржи — поправьте под свой уровень аккаунта.
          </p>
        </CardContent>
      </Card>

      {/* ── Strategy ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium inline-flex items-center gap-1.5">
            Стратегия
            <Hint text="Правила, по которым бот решает, когда открывать и закрывать спреды. Начните с порогов и объёма — продвинутые настройки редко требуют правки." />
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {/* — Основное: влияет на каждую сделку — */}
          <div className="grid grid-cols-2 gap-2">
            <NumField
              id="entryThresholdPct"
              label="Входить при выгоде от"
              tooltip="Минимальная чистая выгода (после комиссий и запасов), при которой открывается спред. Больше порог — реже входы, но каждый вход надёжнее."
              value={draft.entryThresholdPct}
              onCommit={(n) => set({ entryThresholdPct: n })}
              step="0.05"
              hint="чистая выгода ≥ порога"
              suffix="%"
            />
            <NumField
              id="exitThresholdPct"
              label="Закрывать при сужении до"
              tooltip="Спред закрывается, когда расхождение сузится до этой величины: прибыль фиксируется. Меньше значение — дольше ждём схождения."
              value={draft.exitThresholdPct}
              onCommit={(n) => set({ exitThresholdPct: n })}
              step="0.05"
              hint="расхождение ≤ порога"
              suffix="%"
            />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <NumField
              id="tradeUsdPerPair"
              label="Объём на пару"
              tooltip="Сколько долларов идёт в каждую ногу спреда. Глубина стакана должна этот объём вместить — иначе он урезается."
              value={draft.tradeUsdPerPair}
              onCommit={(n) => set({ tradeUsdPerPair: n })}
              step="50"
              hint={`на каждую ногу · маржа ≈ $${marginPerPair.toLocaleString("ru-RU", { maximumFractionDigits: 0 })}`}
              suffix="$"
            />
            <NumField
              id="leverage"
              label="Плечо"
              tooltip="Кредитное плечо на бирже: во столько раз меньше залога требуется. Больше плечо — больше риск ликвидации при движении цен."
              value={draft.leverage}
              onCommit={(n) => set({ leverage: n })}
              step="1"
              hint="влияет на маржу и PnL% от залога"
              suffix="x"
            />
          </div>
          <NumField
            id="maxOpenPairs"
            label="Макс. одновременных пар"
            tooltip="Сколько спредов разрешено держать открытыми одновременно. Каждый спред занимает одну «пару» слотов и две позиции на биржах."
            value={draft.maxOpenPairs}
            onCommit={(n) => set({ maxOpenPairs: Math.round(n) })}
            step="1"
            hint={`1 пара = лонг + шорт = 2 биржевые позиции → сейчас до ${maxLegs} позиций (по ${draft.maxOpenPairs} монетам)`}
          />
          <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
            <div>
              <p className="text-xs font-medium inline-flex items-center gap-1.5">
                Авто-торговля (демо)
                <Hint text="Бот сам открывает спред, когда чистая выгода доходит до порога входа, и сам закрывает по порогу выхода, стоп-лоссу или лимиту времени. Работает только в демо-режиме. Тики делает сервер: вкладку можно закрыть — авто-торговля и мониторинг продолжатся." />
              </p>
              <p className="text-[11px] text-muted-foreground">
                Открывать/закрывать по сигналам автоматически — даже при закрытой вкладке
              </p>
            </div>
            <Switch checked={draft.autoTrade} onCheckedChange={(v) => set({ autoTrade: v })} />
          </div>

          <div className="space-y-3 rounded-md border border-border px-3 py-2">
            <div className="flex items-center justify-between gap-3">
              <div>
                <p className="text-xs font-medium inline-flex items-center gap-1.5">
                  Maker-вход
                  <Hint text="Для бота на реальном счёте (конфиг выгружается из терминала): первая нога открывается лимитным ордером по своей цене и ждёт исполнения до таймаута. Ордер может не исполниться за это время — тогда бот отменяет его и входит как обычно, по рыночной цене. Демо-терминал эту настройку не использует." />
                </p>
                <p className="text-[11px] text-muted-foreground">
                  Дешевле по комиссиям, но вход не гарантирован; без исполнителя — откат на обычный вход
                </p>
              </div>
              <Switch
                checked={draft.makerEntry}
                onCheckedChange={(v) => set({ makerEntry: v })}
                aria-label="Maker-вход"
              />
            </div>
            {draft.makerEntry && (
              <NumField
                id="makerTimeoutSec"
                label="Ожидание maker-ордера"
                tooltip="Сколько секунд бот ждёт исполнения лимитного ордера первой ноги. Если ордер не исполнен — остаток отменяется и вход идёт по рыночной цене. Меньше — чаще откат на рыночный вход, больше — дольше окно, в котором вторая нога ещё не открыта."
                value={draft.makerTimeoutSec}
                onCommit={(n) => set({ makerTimeoutSec: n })}
                step="5"
                hint="если не исполнился — вход по рынку"
                suffix="с"
              />
            )}
          </div>

          {/* — Продвинутые: запасы и защита — свёрнуто, дефолтов хватает — */}
          <Collapsible>
            <CollapsibleTrigger className="group w-full flex items-center justify-between gap-2 border-t border-border pt-2.5 text-xs text-muted-foreground hover:text-foreground transition-colors">
              <span className="inline-flex items-center gap-1.5">
                <Settings2 className="h-3.5 w-3.5" />
                Продвинутые настройки
                <span className="text-[10px] text-muted-foreground/70">
                  (запасы, стоп-лосс, паузы)
                </span>
              </span>
              <ChevronDown className="h-3.5 w-3.5 shrink-0 transition-transform group-data-[state=open]:rotate-180" />
            </CollapsibleTrigger>
            <CollapsibleContent className="space-y-3 pt-3">
              <div className="grid grid-cols-2 gap-2">
                <NumField
                  id="slippageBufferPct"
                  label="Запас на проскальзывание"
                  tooltip="Цены могут уехать, пока ордера едут на биржи. Этот % дополнительно вычитается из выгоды, чтобы сигнал не переоценивал исполнение."
                  value={draft.slippageBufferPct}
                  onCommit={(n) => set({ slippageBufferPct: n })}
                  step="0.01"
                  suffix="%"
                />
                <NumField
                  id="fundingBufferPct"
                  label="Запас на funding-платежи"
                  tooltip="Пока позиция открыта, биржи начисляют funding (плату за удержание). Этот % вычитается из выгоды как компенсация."
                  value={draft.fundingBufferPct}
                  onCommit={(n) => set({ fundingBufferPct: n })}
                  step="0.01"
                  suffix="%"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <NumField
                  id="stopLossWidenPct"
                  label="Стоп-лосс (шире входа)"
                  tooltip="Аварийное закрытие с убытком, если расхождение не сузится, а РАСШИРИТСЯ до «вход + это значение». 0 = выключено."
                  value={draft.stopLossWidenPct}
                  onCommit={(n) => set({ stopLossWidenPct: n })}
                  step="0.1"
                  hint="0 = выкл."
                  suffix="%"
                />
                <NumField
                  id="maxHoldMinutes"
                  label="Макс. время удержания"
                  tooltip="Позиция закрывается по времени, даже если спред не сошёлся: деньги не «зависают» в рынке бесконечно. 0 = без лимита."
                  value={draft.maxHoldMinutes}
                  onCommit={(n) => set({ maxHoldMinutes: n })}
                  step="10"
                  hint="0 = без лимита"
                  suffix="мин"
                />
              </div>
              <NumField
                id="reentryCooldownSec"
                label="Пауза перед повторным входом"
                tooltip="После закрытия по стоп-лоссу или лимиту времени бот выжидает это время, прежде чем снова входить в ту же монету. Защита от «пилы». 0 = выкл."
                value={draft.reentryCooldownSec}
                onCommit={(n) => set({ reentryCooldownSec: n })}
                step="30"
                hint="после стоп-лосса/лимита удержания; 0 = выкл."
                suffix="с"
              />
              <NumField
                id="demoStartingBalanceUsdt"
                label="Стартовый демо-баланс"
                tooltip="Виртуальный стартовый баланс демо-счёта. Применяется при сбросе демо (кнопка в шапке)."
                value={draft.demoStartingBalanceUsdt}
                onCommit={(n) => set({ demoStartingBalanceUsdt: n })}
                step="100"
                hint="применяется при сбросе демо"
                suffix="$"
              />
            </CollapsibleContent>
          </Collapsible>

          <Separator />
          <Button className="w-full" onClick={() => save()} disabled={saving}>
            {saving ? <Loader2 className="h-4 w-4 animate-spin" /> : <Save className="h-4 w-4" />}
            Сохранить настройки
          </Button>
          <p className="text-[11px] text-muted-foreground text-center">
            Монеты применяются сразу, остальное — после сохранения.
          </p>
        </CardContent>
      </Card>

      <Badge
        variant="outline"
        className="justify-center whitespace-normal text-center leading-snug py-1.5 text-[11px] text-muted-foreground font-normal"
      >
        Сигналы считаются по реальным ценам исполнения — ask/bid и VWAP по стакану
      </Badge>
    </div>
  );
}

function Skeleton() {
  return <div className="h-8 rounded-md bg-muted/60 animate-pulse" />;
}
