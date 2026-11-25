"use client";

/**
 * HelpDialog — «Как это работает»: онбординг простым языком.
 * Открывается кнопкой ⓘ-помощи в шапке; при первом визите — автоматически
 * (флаг в localStorage, повторно не показываем).
 */

import { useEffect, useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { CircleHelp, ArrowRight, LineChart, Wallet, Scale } from "lucide-react";

const LS_KEY = "farb_help_seen_v1";

export function HelpDialog({ mode }: { mode: "demo" | "real" }) {
  const [open, setOpen] = useState(false);

  // первый визит → показываем онбординг один раз; открытие отложено
  // на after-paint (lint: set-state-in-effect; заодно нет hydration-мисматча)
  useEffect(() => {
    let seen = false;
    try {
      seen = Boolean(localStorage.getItem(LS_KEY));
    } catch {
      /* приватный режим — просто не показываем авто-онбординг */
    }
    if (seen) return;
    const id = setTimeout(() => {
      try {
        localStorage.setItem(LS_KEY, "1");
      } catch {
        /* ignore */
      }
      setOpen(true);
    }, 50);
    return () => clearTimeout(id);
  }, []);

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="gap-1.5">
          <CircleHelp className="h-3.5 w-3.5" />
          <span className="hidden sm:inline">Как это работает</span>
          <span className="sm:hidden">Справка</span>
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-lg max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Терминал спред-конвергенции — краткая инструкция</DialogTitle>
          <DialogDescription>
            3 минуты чтения — и все числа на экране станут понятными.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-5 text-sm leading-relaxed">
          <section>
            <h3 className="font-semibold mb-1.5 flex items-center gap-2">
              <Scale className="h-4 w-4 text-primary" />
              Идея простыми словами
            </h3>
            <p className="text-muted-foreground">
              Одна и та же монета торгуется на двух биржах, и цены иногда расходятся.
              Терминал ловит момент: <b className="text-foreground">покупаем на дешёвой бирже</b>{" "}
              ( ЛОНГ) и <b className="text-foreground">продаём на дорогой</b> (ШОРТ). Когда цены
              снова сходятся — закрываем обе сделки, и разница остаётся вам. Отсюда название:
              спред (разница цен) конвергирует (сходится).
            </p>
          </section>

          <section>
            <h3 className="font-semibold mb-1.5 flex items-center gap-2">
              <ArrowRight className="h-4 w-4 text-primary" />
              Как проходит цикл
            </h3>
            <ol className="list-decimal list-inside space-y-1 text-muted-foreground">
              <li>
                <b className="text-foreground">Ждём расхождения.</b> Терминал постоянно считает,
                выгодно ли входить прямо сейчас (см. «чистая выгода» ниже).
              </li>
              <li>
                <b className="text-foreground">Открываем спред.</b> Две сделки сразу: покупка на
                одной бирже, продажа на другой. Кнопка «Открыть спред» в мониторе — или включите
                авто-торговлю, и бот будет делать это сам.
              </li>
              <li>
                <b className="text-foreground">Ждём схождения.</b> Следим за графиком
                расхождения: он должен сузиться до порога выхода.
              </li>
              <li>
                <b className="text-foreground">Закрываем.</b> Обе ноги закрываются, прибыль
                фиксируется в истории циклов.
              </li>
            </ol>
          </section>

          <section>
            <h3 className="font-semibold mb-1.5 flex items-center gap-2">
              <LineChart className="h-4 w-4 text-primary" />
              Главные числа на экране
            </h3>
            <dl className="space-y-2 text-muted-foreground">
              <div>
                <dt className="font-medium text-foreground">Чистая выгода (net edge)</dt>
                <dd>
                  Насколько выгоден вход <i>после</i> всех комиссий и запасов. Главное число:
                  пока оно ниже порога входа — входить не стоит, бот ждёт.
                </dd>
              </div>
              <div>
                <dt className="font-medium text-foreground">Расхождение (gross)</dt>
                <dd>
                  На сколько % цена на дорогой бирже выше, чем на дешёвой, прямо сейчас. Это
                  «сырая» разница — до вычета комиссий.
                </dd>
              </div>
              <div>
                <dt className="font-medium text-foreground">Порог входа / выхода</dt>
                <dd>
                  Вход — минимальная чистая выгода для открытия. Выход — закрываем, когда
                  расхождение сузится до этой величины. Обе линии видны на графике.
                </dd>
              </div>
              <div>
                <dt className="font-medium text-foreground">VWAP</dt>
                <dd>
                  Средняя цена, по которой реально заполнится ваш объём — с учётом глубины
                  стакана, а не только лучшей цены. Терминал считает сигналы по VWAP, чтобы
                  не переоценивать выгоду.
                </dd>
              </div>
            </dl>
          </section>

          <section>
            <h3 className="font-semibold mb-1.5 flex items-center gap-2">
              <Wallet className="h-4 w-4 text-primary" />
              Демо и реал — в чём разница
            </h3>
            <p className="text-muted-foreground">
              Сейчас вы в режиме <b className={mode === "demo" ? "text-emerald-400" : "text-rose-400"}>
              {mode === "demo" ? "ДЕМО" : "РЕАЛ"}</b>.
              {mode === "demo"
                ? " Деньги виртуальные, но цены, комиссии и глубина стаканов — настоящие: это безопасный тренажёр на реальном рынке."
                : " Веб-терминал показывает сигналы, но ордера не отправляет: исполнение выполняет локальный CLI-бот на вашей машине."}
            </p>
            <p className="text-muted-foreground mt-1.5">
              В режиме реал ордера всегда отправляет только ваш собственный бот — веб-терминал
              не имеет доступа к ключам бирж. Переключатель режимов — в шапке.
            </p>
          </section>

          <section className="rounded-md border border-border bg-muted/30 p-3">
            <h3 className="font-semibold mb-1 text-xs uppercase tracking-wide">
              Что где на экране
            </h3>
            <p className="text-xs text-muted-foreground leading-relaxed">
              <b className="text-foreground">Слева</b> — настройки (монеты, биржи, пороги).{" "}
              <b className="text-foreground">В центре</b> — монитор выбранной монеты и кнопки
              Открыть/Закрыть. <b className="text-foreground">Справа</b> — счёт и позиции.{" "}
              <b className="text-foreground">Внизу</b> — скринер: живые мини-графики по всем
              монетам списка. Нажмите на монету в любом списке — монитор переключится на неё.
            </p>
          </section>
        </div>
      </DialogContent>
    </Dialog>
  );
}
