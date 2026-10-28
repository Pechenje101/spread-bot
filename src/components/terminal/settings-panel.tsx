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
import { Loader2, Plus, Save, X } from "lucide-react";
import { toast } from "sonner";
import type { SymbolSnapshot, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, VENUE_IDS, type VenueId } from "@/lib/venues";
import { SymbolsDialog } from "./symbols-dialog";
import { NumField } from "./num-field";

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
          <CardTitle className="text-sm font-medium">Монеты (watchlist)</CardTitle>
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
          <CardTitle className="text-sm font-medium">Биржи и комиссии</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            {venueSelect("venueA", "Биржа A")}
            {venueSelect("venueB", "Биржа B")}
          </div>
          <div className="grid grid-cols-2 gap-2">
            <NumField id="feeA" label="Taker A, %" value={draft.feeA} onCommit={(n) => set({ feeA: n })} step="0.005" suffix="%" />
            <NumField id="feeB" label="Taker B, %" value={draft.feeB} onCommit={(n) => set({ feeB: n })} step="0.005" suffix="%" />
          </div>
          <p className="text-[11px] text-muted-foreground">
            Комиссия подставится из дефолта при смене биржи — поправьте под свой уровень аккаунта.
          </p>
        </CardContent>
      </Card>

      {/* ── Strategy ── */}
      <Card>
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium">Стратегия</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            <NumField id="entryThresholdPct" label="Порог входа" value={draft.entryThresholdPct} onCommit={(n) => set({ entryThresholdPct: n })} step="0.05" hint="net_edge ≥ порога" suffix="%" />
            <NumField id="exitThresholdPct" label="Порог выхода" value={draft.exitThresholdPct} onCommit={(n) => set({ exitThresholdPct: n })} step="0.05" hint="спред сошёлся до…" suffix="%" />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <NumField id="tradeUsdPerPair" label="Объём на пару" value={draft.tradeUsdPerPair} onCommit={(n) => set({ tradeUsdPerPair: n })} step="50" hint={`на каждую ногу · маржа ≈ $${marginPerPair.toLocaleString("ru-RU", { maximumFractionDigits: 0 })}`} suffix="$" />
            <NumField id="leverage" label="Плечо" value={draft.leverage} onCommit={(n) => set({ leverage: n })} step="1" hint="влияет на маржу и PnL% от залога" suffix="x" />
          </div>
          <NumField
            id="maxOpenPairs"
            label="Макс. одновременных пар"
            value={draft.maxOpenPairs}
            onCommit={(n) => set({ maxOpenPairs: Math.round(n) })}
            step="1"
            hint={`1 пара = лонг + шорт = 2 биржевые позиции → сейчас до ${maxLegs} позиций (по ${draft.maxOpenPairs} монетам)`}
          />
          <div className="grid grid-cols-2 gap-2">
            <NumField id="slippageBufferPct" label="Слиппедж-буфер" value={draft.slippageBufferPct} onCommit={(n) => set({ slippageBufferPct: n })} step="0.01" suffix="%" />
            <NumField id="fundingBufferPct" label="Funding-буфер" value={draft.fundingBufferPct} onCommit={(n) => set({ fundingBufferPct: n })} step="0.01" suffix="%" />
          </div>
          <div className="grid grid-cols-2 gap-2">
            <NumField id="stopLossWidenPct" label="Стоп-лосс (шире входа)" value={draft.stopLossWidenPct} onCommit={(n) => set({ stopLossWidenPct: n })} step="0.1" hint="0 = выкл." suffix="%" />
            <NumField id="maxHoldMinutes" label="Макс. удержание" value={draft.maxHoldMinutes} onCommit={(n) => set({ maxHoldMinutes: n })} step="10" hint="0 = без лимита" suffix="мин" />
          </div>
          <NumField
            id="reentryCooldownSec"
            label="Кулдаун ре-входа"
            value={draft.reentryCooldownSec}
            onCommit={(n) => set({ reentryCooldownSec: n })}
            step="30"
            hint="Пауза перед повторным входом после стоп-лосса/лимита удержания; 0 = выкл."
            suffix="с"
          />
          <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
            <div>
              <p className="text-xs font-medium">Авто-торговля (demo)</p>
              <p className="text-[11px] text-muted-foreground">Открывать/закрывать по сигналам автоматически</p>
            </div>
            <Switch checked={draft.autoTrade} onCheckedChange={(v) => set({ autoTrade: v })} />
          </div>
          <NumField id="demoStartingBalanceUsdt" label="Стартовый демо-баланс" value={draft.demoStartingBalanceUsdt} onCommit={(n) => set({ demoStartingBalanceUsdt: n })} step="100" hint="Применяется к балансу счёта" suffix="$" />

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

      <Badge variant="outline" className="justify-center text-[11px] text-muted-foreground font-normal">
        Сигнал строго по исполняемым ценам: ask/bid, VWAP 50 уровней стакана
      </Badge>
    </div>
  );
}

function Skeleton() {
  return <div className="h-8 rounded-md bg-muted/60 animate-pulse" />;
}
