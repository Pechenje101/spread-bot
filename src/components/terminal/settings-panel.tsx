"use client";

import { useEffect, useState } from "react";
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

interface SettingsPanelProps {
  settings: TerminalSettings | undefined;
  snapshots: SymbolSnapshot[];
  activeSymbol: string;
  onSelectSymbol: (s: string) => void;
  onSaved: () => void;
}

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

  useEffect(() => {
    if (settings && !draft) setDraft({ ...settings });
  }, [settings, draft]);

  // mode переключается вне панели (кнопки ДЕМО/РЕАЛ в шапке): подтягиваем в draft,
  // иначе полное сохранение молча откатило бы режим к устаревшему значению
  useEffect(() => {
    if (settings && draft && settings.mode !== draft.mode) {
      setDraft((prev) => (prev ? { ...prev, mode: settings.mode } : prev));
    }
  }, [settings, draft]);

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

  const set = (patch: Partial<TerminalSettings>) => setDraft({ ...draft, ...patch });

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
      setDraft((prev) => (prev ? { ...prev, ...(patch ?? j.settings) } : prev));
      toast.success("Настройки сохранены");
      onSaved();
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Ошибка сохранения");
    } finally {
      setSaving(false);
    }
  };

  const addSymbol = async () => {
    const s = newSymbol.toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim();
    if (!/^[A-Z0-9]{1,12}$/.test(s)) {
      toast.error("Тикер: только латиница/цифры, например SOL или ERA");
      return;
    }
    if (draft.symbols.includes(s)) {
      toast.info(`${s} уже в списке`);
      setNewSymbol("");
      return;
    }
    if (draft.symbols.length >= 8) {
      toast.error("Максимум 8 монет в списке");
      return;
    }
    setNewSymbol("");
    await save({ symbols: [...draft.symbols, s] });
  };

  const removeSymbol = async (s: string) => {
    await save({ symbols: draft.symbols.filter((x) => x !== s) });
  };

  const numField = (
    label: string,
    key: keyof TerminalSettings,
    step: string,
    hint?: string,
    suffix?: string
  ) => (
    <div className="space-y-1">
      <Label htmlFor={key} className="text-xs text-muted-foreground">
        {label}
      </Label>
      <div className="relative">
        <Input
          id={key}
          type="number"
          step={step}
          className="num pr-9 h-8"
          value={String(draft[key] ?? "")}
          onChange={(e) => set({ [key]: parseFloat(e.target.value) || 0 } as Partial<TerminalSettings>)}
        />
        {suffix ? (
          <span className="absolute right-2.5 top-1/2 -translate-y-1/2 text-xs text-muted-foreground">
            {suffix}
          </span>
        ) : null}
      </div>
      {hint ? <p className="text-[11px] text-muted-foreground leading-tight">{hint}</p> : null}
    </div>
  );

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
            <Button size="sm" variant="secondary" className="h-8 px-2.5" onClick={addSymbol}>
              <Plus className="h-3.5 w-3.5" />
            </Button>
          </div>
          <p className="text-[11px] text-muted-foreground">
            Любые монеты перпетуалов — бот сканирует все за цикл. До 8 штук.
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
            {numField("Taker A, %", "feeA", "0.005", undefined, "%")}
            {numField("Taker B, %", "feeB", "0.005", undefined, "%")}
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
            {numField("Порог входа", "entryThresholdPct", "0.05", "net_edge ≥ порога", "%")}
            {numField("Порог выхода", "exitThresholdPct", "0.05", "спред сошёлся до…", "%")}
          </div>
          {numField("Объём на пару ($ на ногу)", "tradeUsdPerPair", "50", "Маржа 1x: нужно 2× объёма", "$")}
          <div className="grid grid-cols-2 gap-2">
            {numField("Слиппедж-буфер", "slippageBufferPct", "0.01", undefined, "%")}
            {numField("Funding-буфер", "fundingBufferPct", "0.01", undefined, "%")}
          </div>
          <div className="grid grid-cols-2 gap-2">
            {numField("Стоп-лосс (шире входа)", "stopLossWidenPct", "0.1", "0 = выкл.", "%")}
            {numField("Макс. удержание", "maxHoldMinutes", "10", "0 = без лимита", "мин")}
          </div>
          {numField(
            "Кулдаун ре-входа",
            "reentryCooldownSec",
            "30",
            "Пауза перед повторным входом после стоп-лосса/лимита удержания; 0 = выкл.",
            "с"
          )}
          <div className="flex items-center justify-between rounded-md border border-border px-3 py-2">
            <div>
              <p className="text-xs font-medium">Авто-торговля (demo)</p>
              <p className="text-[11px] text-muted-foreground">Открывать/закрывать по сигналам автоматически</p>
            </div>
            <Switch checked={draft.autoTrade} onCheckedChange={(v) => set({ autoTrade: v })} />
          </div>
          {numField("Стартовый демо-баланс", "demoStartingBalanceUsdt", "100", "Применяется к балансу счёта", "$")}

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
