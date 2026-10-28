"use client";

/**
 * Каталог монет — удобный выбор: пересечение перпетуалов выбранной пары бирж,
 * сортировка по 24h объёму, поиск по тикеру, добавление в один клик.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { ListPlus, Loader2, Plus, Search, Check } from "lucide-react";
import { toast } from "sonner";
import type { SymbolCatalogItem, SymbolCatalogResponse, TerminalSettings } from "@/lib/terminal-types";
import { VENUES, type VenueId } from "@/lib/venues";

const MAX_SYMBOLS = 8;

function fmtVol(v: number): string {
  if (!Number.isFinite(v) || v <= 0) return "—";
  if (v >= 1e9) return `${(v / 1e9).toFixed(2)} млрд`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(1)} млн`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(0)} тыс`;
  return v.toFixed(0);
}

function Chg({ v }: { v: number | null }) {
  if (v === null || !Number.isFinite(v)) return <span className="text-muted-foreground">—</span>;
  return (
    <span className={v >= 0 ? "text-emerald-400" : "text-rose-400"}>
      {v >= 0 ? "+" : ""}
      {v.toFixed(1)}%
    </span>
  );
}

export function SymbolsDialog({
  settings,
  onAdd,
}: {
  settings: TerminalSettings | undefined;
  onAdd: (symbol: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [items, setItems] = useState<SymbolCatalogItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const queryRef = useRef("");
  queryRef.current = query;

  const venueA = settings?.venueA ?? "";
  const venueB = settings?.venueB ?? "";
  const watch = settings?.symbols ?? [];

  const load = async () => {
    if (!venueA || !venueB || venueA === venueB) {
      setError("Выберите две разные биржи в настройках");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/symbols?venueA=${encodeURIComponent(venueA)}&venueB=${encodeURIComponent(venueB)}`);
      const j = (await res.json()) as SymbolCatalogResponse;
      if (!j.ok) throw new Error(j.reason ?? "каталог недоступен");
      setItems(j.items);
      if (j.partial) toast.warning("Один из каталогов бирж не ответил — список может быть неполным");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Не удалось загрузить каталог");
    } finally {
      setLoading(false);
    }
  };

  // загружаем каталог при открытии диалога
  useEffect(() => {
    if (open && items === null && !loading) load();
  }, [open]);

  // при смене пары бирж — сброс кэша диалога
  useEffect(() => {
    setItems(null);
    setError(null);
  }, [venueA, venueB]);

  const filtered = useMemo(() => {
    if (!items) return [];
    const q = query.trim().toUpperCase();
    if (!q) return items;
    return items.filter((it) => it.base.includes(q));
  }, [items, query]);

  const full = watch.length >= MAX_SYMBOLS;

  const tryAdd = (base: string) => {
    if (full) {
      toast.error(`Максимум ${MAX_SYMBOLS} монет в списке`);
      return;
    }
    if (watch.includes(base)) return;
    onAdd(base);
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button size="sm" variant="secondary" className="h-8 gap-1.5 text-xs">
          <ListPlus className="h-3.5 w-3.5" />
          Каталог монет
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Выбор монет · {VENUES[venueA as VenueId]?.name ?? venueA} × {VENUES[venueB as VenueId]?.name ?? venueB}</DialogTitle>
          <DialogDescription>
            Пересечение перпетуалов двух бирж, сортировка по объёму за 24 ч. Нажмите на монету, чтобы добавить или убрать.
          </DialogDescription>
        </DialogHeader>

        <div className="relative">
          <Search className="absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-muted-foreground" />
          <Input
            placeholder="Поиск тикера, напр. DOOD…"
            value={query}
            onChange={(e) => setQuery(e.target.value.toUpperCase())}
            className="h-9 pl-8 num uppercase"
          />
        </div>

        {loading ? (
          <div className="flex items-center justify-center gap-2 py-10 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" /> Загружаем каталог бирж…
          </div>
        ) : error ? (
          <div className="py-6 text-center space-y-2">
            <p className="text-sm text-destructive">{error}</p>
            <Button size="sm" variant="outline" onClick={load}>Повторить</Button>
          </div>
        ) : (
          <>
            <div className="terminal-scroll max-h-[46vh] overflow-y-auto -mx-1 px-1 space-y-1">
              {filtered.length === 0 ? (
                <p className="text-xs text-muted-foreground text-center py-6">
                  {items?.length ? "Ничего не найдено по запросу" : "Каталог пуст"}
                </p>
              ) : (
                filtered.map((it) => {
                  const inList = watch.includes(it.base);
                  return (
                    <button
                      key={it.base}
                      onClick={() => tryAdd(it.base)}
                      disabled={inList}
                      className={`w-full flex items-center justify-between gap-2 rounded-md border px-2.5 py-2 text-sm transition-colors ${
                        inList
                          ? "border-emerald-500/30 bg-emerald-500/5"
                          : "border-border hover:bg-accent"
                      }`}
                      aria-label={inList ? `${it.base} уже в списке` : `Добавить ${it.base}`}
                    >
                      <span className="flex items-center gap-2 min-w-0">
                        <span className="num font-semibold">{it.base}</span>
                        {inList ? (
                          <Badge className="bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 gap-0.5 text-[10px] px-1">
                            <Check className="h-2.5 w-2.5" /> в списке
                          </Badge>
                        ) : null}
                      </span>
                      <span className="flex items-center gap-3 text-[11px] num shrink-0">
                        <span className="text-muted-foreground">${fmtVol(it.volUsd)}</span>
                        <span className="w-20 text-right"><Chg v={it.chgA} /></span>
                        <span className="w-20 text-right"><Chg v={it.chgB} /></span>
                        {inList ? (
                          <span className="w-5" />
                        ) : (
                          <Plus className={`h-3.5 w-3.5 ${full ? "text-muted-foreground/40" : "text-primary"}`} />
                        )}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
            <p className="text-[11px] text-muted-foreground">
              Столбцы % — суточное изменение цены на первой и второй бирже. Объём — минимум из двух бирж (жидкость пары). До {MAX_SYMBOLS} монет.
            </p>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
