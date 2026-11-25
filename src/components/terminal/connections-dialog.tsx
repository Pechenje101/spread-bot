"use client";

import { useCallback, useEffect, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import {
  Check,
  EyeOff,
  KeyRound,
  MonitorSmartphone,
  RefreshCcw,
  ShieldAlert,
  TerminalSquare,
  X,
} from "lucide-react";
import { toast } from "sonner";
import type {
  CredentialsResponse,
  CredVenueStatus,
  TerminalSettings,
} from "@/lib/terminal-types";

const BACKEND_LABEL: Record<string, string> = {
  keyring: "keyring · системный кейчейн",
  "systemd-creds": "systemd-creds · привязка к машине",
  age: "age · шифрованный файл",
  json: "plaintext JSON (небезопасно)",
  none: "хранилище не найдено",
};

function KeyRow({
  name,
  label,
  present,
  source,
  mask,
  optional = false,
}: {
  name: string;
  label: string;
  present: boolean;
  source: string | null;
  mask: string | null;
  optional?: boolean;
}) {
  return (
    <div className="flex items-center gap-2 py-1 text-xs min-w-0">
      {present ? (
        <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-emerald-500/20">
          <Check className="h-3 w-3 text-emerald-400" />
        </span>
      ) : (
        <span className="flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-rose-500/15">
          <X className="h-3 w-3 text-rose-400" />
        </span>
      )}
      <span className={present ? "text-foreground/90" : "text-muted-foreground"}>{label}</span>
      <code className="num text-[10px] text-muted-foreground/70 truncate hidden sm:inline">{name}</code>
      <span className="ml-auto flex items-center gap-1.5 shrink-0">
        {mask ? (
          <span className="num text-[10px] px-1.5 py-0.5 rounded bg-muted text-muted-foreground">{mask}</span>
        ) : null}
        {source ? (
          <Badge
            variant="outline"
            className="text-[9px] px-1.5 py-0 h-4 text-muted-foreground"
            title={source === "env" ? "Задан переменной окружения" : "Из хранилища (keyring/age/json)"}
          >
            {source === "env" ? "env" : "хранилище"}
          </Badge>
        ) : optional ? (
          <Badge variant="outline" className="text-[9px] px-1.5 py-0 h-4 text-muted-foreground/60">
            опц.
          </Badge>
        ) : null}
      </span>
    </div>
  );
}

function VenueCard({ v, isPairVenue }: { v: CredVenueStatus; isPairVenue: boolean }) {
  const presentCount = v.keys.filter((k) => k.present).length;
  const partial = !v.ready && presentCount > 0;
  return (
    <div
      className={`rounded-lg border p-3 ${
        v.ready
          ? "border-emerald-500/30 bg-emerald-500/5"
          : partial
            ? "border-amber-500/30 bg-amber-500/5"
            : "border-border bg-muted/20"
      }`}
    >
      <div className="flex items-center gap-2 mb-1.5">
        <span className="text-sm font-semibold">{v.name}</span>
        <Badge variant="outline" className="text-[9px] px-1.5 py-0 h-4 text-muted-foreground">
          {v.type === "cex" ? "CEX" : "DEX"}
        </Badge>
        {isPairVenue ? (
          <Badge className="text-[9px] px-1.5 py-0 h-4 bg-primary/15 text-primary border border-primary/30">
            рабочая пара
          </Badge>
        ) : null}
        <span className="ml-auto">
          {v.ready ? (
            <Badge className="bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 text-[10px]">
              готов
            </Badge>
          ) : partial ? (
            <Badge className="bg-amber-500/15 text-amber-300 border border-amber-500/40 text-[10px]">
              {presentCount}/{v.keys.length}
            </Badge>
          ) : (
            <Badge variant="outline" className="text-[10px] text-muted-foreground">
              нет ключей
            </Badge>
          )}
        </span>
      </div>
      <div className="divide-y divide-border/50">
        {v.keys.map((k) => (
          <KeyRow key={k.name} {...k} />
        ))}
        {v.flags.map((f) => (
          <div key={f.name} className="flex items-center gap-2 py-1 text-xs">
            <span
              className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full ${
                f.on ? "bg-emerald-500/20" : "bg-muted"
              }`}
            >
              {f.on ? (
                <Check className="h-3 w-3 text-emerald-400" />
              ) : (
                <EyeOff className="h-3 w-3 text-muted-foreground" />
              )}
            </span>
            <span className={f.on ? "text-foreground/90" : "text-muted-foreground"}>{f.label}</span>
            <span className="ml-auto">
              <Badge
                variant="outline"
                className={`text-[9px] px-1.5 py-0 h-4 ${
                  f.on ? "text-emerald-400 border-emerald-500/40" : "text-muted-foreground"
                }`}
              >
                {f.on ? "включён" : "выключен"}
              </Badge>
            </span>
          </div>
        ))}
      </div>
      {v.optionalKeys.length ? (
        <details className="mt-1.5 group">
          <summary className="cursor-pointer text-[11px] text-muted-foreground hover:text-foreground select-none">
            Дополнительные ключи ({v.optionalKeys.filter((k) => k.present).length}/{v.optionalKeys.length})
          </summary>
          <div className="mt-1">
            {v.optionalKeys.map((k) => (
              <KeyRow key={k.name} {...k} optional />
            ))}
          </div>
        </details>
      ) : null}
    </div>
  );
}

export function ConnectionsDialog({
  settings,
  mode,
}: {
  settings?: TerminalSettings;
  mode?: string;
}) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<CredentialsResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async (force = false) => {
    setLoading(true);
    try {
      const res = await fetch(`/api/credentials${force ? "?refresh=1" : ""}`);
      const j = (await res.json()) as CredentialsResponse;
      setData(j);
      if (j.ok) toast.message("Статус ключей обновлён");
      else toast.error(j.reason ?? "Статус недоступен");
    } catch {
      toast.error("Сетевая ошибка при запросе статуса ключей");
    } finally {
      setLoading(false);
    }
  }, []);

  // грузим при каждом открытии (сервер кэширует на 30 с — дёшево)
  useEffect(() => {
    if (open && !data && !loading) load();
  }, [open, data, loading, load]);

  const venues = data?.ok ? (data.venues ?? []) : [];
  const pairVenues = [settings?.venueA, settings?.venueB].filter(Boolean) as string[];
  const pairReady =
    venues.length > 0 &&
    pairVenues.every((id) => venues.find((v) => v.id === id)?.ready);
  const readyCount = venues.filter((v) => v.ready).length;

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="gap-1.5" aria-label="Подключения бирж">
          <KeyRound className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Подключения</span>
          {mode === "real" && data?.ok && !pairReady ? (
            <span className="h-2 w-2 rounded-full bg-rose-400 pulse-dot" title="Ключи рабочей пары не готовы" />
          ) : null}
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-3xl max-h-[85vh] overflow-y-auto terminal-scroll">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            Подключения бирж
            <Button
              variant="ghost"
              size="sm"
              className="h-7 px-2 gap-1 text-xs"
              onClick={() => load(true)}
              disabled={loading}
            >
              <RefreshCcw className={`h-3 w-3 ${loading ? "animate-spin" : ""}`} />
              Обновить
            </Button>
          </DialogTitle>
          <DialogDescription>
            Только статус: секреты не покидают вашу машину, браузер получает факт наличия ключа
            и отпечаток вида <code className="num text-xs bg-muted px-1 rounded">ABCD…1234</code> для API-ключей.
            Режим real читает эти же ключи локальным CLI-ботом.
          </DialogDescription>
        </DialogHeader>

        {!data && loading ? (
          <div className="py-10 text-center text-sm text-muted-foreground">Чтение статуса ключей…</div>
        ) : null}

        {data && !data.ok ? (
          <Alert variant="destructive">
            <ShieldAlert className="h-4 w-4" />
            <AlertTitle>Статус недоступен</AlertTitle>
            <AlertDescription className="text-xs leading-relaxed">
              {data.reason}
              <br />
              Статус читается локальным скриптом{" "}
              <code className="num bg-muted px-1 rounded">
                funding-arb-upstream/scripts/cli/credential_status.py
              </code>{" "}
              — проверьте, что репозиторий бота лежит рядом с терминалом.
            </AlertDescription>
          </Alert>
        ) : null}

        {data?.ok ? (
          <div className="flex flex-col gap-4">
            {/* ── сводка ── */}
            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border p-3 bg-muted/20 text-xs">
              <Badge variant="outline" className="gap-1">
                <MonitorSmartphone className="h-3 w-3" />
                Хранилище: {BACKEND_LABEL[data.backend?.id ?? "none"] ?? data.backend?.id}
              </Badge>
              <Badge variant="outline" className="num">
                готовы {readyCount}/{venues.length} бирж
              </Badge>
              {pairVenues.length === 2 ? (
                <Badge
                  className={
                    pairReady
                      ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40"
                      : "bg-amber-500/15 text-amber-300 border border-amber-500/40"
                  }
                >
                  пара {settings?.venueA}↔{settings?.venueB}: {pairReady ? "ключи на месте" : "ключей не хватает"}
                </Badge>
              ) : null}
              <span className="ml-auto text-muted-foreground num">
                {data.generatedAt ? new Date(data.generatedAt).toLocaleTimeString("ru-RU") : ""}
              </span>
            </div>

            {mode === "real" && !pairReady ? (
              <Alert className="border-rose-500/40 bg-rose-500/10 text-rose-200">
                <ShieldAlert className="h-4 w-4 text-rose-300" />
                <AlertTitle>Real-режим без ключей рабочей пары</AlertTitle>
                <AlertDescription>
                  CLI-бот откажется стартовать (fail-fast: <code className="num">assert_real_mode_ready</code>).
                  Введите ключи командой ниже и нажмите «Обновить».
                </AlertDescription>
              </Alert>
            ) : null}

            {/* ── карточки бирж ── */}
            <div className="grid gap-3 sm:grid-cols-2">
              {venues.map((v) => (
                <VenueCard key={v.id} v={v} isPairVenue={pairVenues.includes(v.id)} />
              ))}
            </div>

            {/* ── telegram ── */}
            {data.telegram ? (
              <div className="rounded-lg border border-border p-3 bg-muted/20">
                <div className="flex items-center gap-2 mb-1">
                  <span className="text-sm font-semibold">Telegram-уведомления</span>
                  <Badge
                    className={
                      data.telegram.ready
                        ? "bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 text-[10px]"
                        : "text-muted-foreground text-[10px]"
                    }
                    variant={data.telegram.ready ? "default" : "outline"}
                  >
                    {data.telegram.ready ? "настроены" : "не настроены"}
                  </Badge>
                  <span className="text-[11px] text-muted-foreground ml-auto">опционально</span>
                </div>
                <div className="divide-y divide-border/50">
                  {data.telegram.keys.map((k) => (
                    <KeyRow key={k.name} {...k} />
                  ))}
                </div>
              </div>
            ) : null}

            {/* ── как добавить ключи ── */}
            <div className="rounded-lg border border-border p-3 text-xs leading-relaxed bg-muted/20">
              <div className="font-semibold mb-1.5 flex items-center gap-1.5">
                <TerminalSquare className="h-3.5 w-3.5" />
                Как добавить ключи (на машине с ботом)
              </div>
              <ol className="list-decimal ml-4 space-y-1 text-muted-foreground">
                <li>
                  Wizard с шифрованием:{" "}
                  <code className="num text-foreground bg-muted px-1 rounded">
                    python3 scripts/cli/setup_credentials.py
                  </code>{" "}
                  — ненужные биржи пропускайте Enter.
                </li>
                <li>
                  Либо переменные окружения (например{" "}
                  <code className="num text-foreground bg-muted px-1 rounded">BYBIT_API_KEY</code>) —
                  env перекрывает хранилища. Ключи dYdX задаются только через env.
                </li>
                <li>
                  Либо файл{" "}
                  <code className="num text-foreground bg-muted px-1 rounded">~/.funding-arb/credentials.json</code>{" "}
                  формата <code className="num">{`{"env": {…}}`}</code> — простой, но открытый вариант.
                </li>
                <li>
                  Проверка без ордеров:{" "}
                  <code className="num text-foreground bg-muted px-1 rounded">
                    python3 scripts/cli/setup_credentials.py --check
                  </code>
                </li>
              </ol>
              <p className="mt-2 text-muted-foreground">
                Безопасность: у ключей — право «чтение + фьючерсы», вывод средств запрещён; IP-белый список
                сервера; для DEX — отдельный торговый кошелёк, не основной сид.
              </p>
            </div>
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
