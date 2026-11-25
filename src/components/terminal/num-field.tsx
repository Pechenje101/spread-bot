"use client";

/**
 * Числовое поле с локальным текстовым буфером: можно стирать и печатать
 * промежуточные значения без «прилипания» к нулю; коммит по blur/Enter.
 * Паттерн draft-or-external: null-драфт = показываем внешнее значение.
 */

import { useState } from "react";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Hint } from "./hint";

export function NumField({
  label,
  value,
  onCommit,
  step,
  hint,
  suffix,
  id,
  tooltip,
}: {
  label: string;
  value: number;
  onCommit: (n: number) => void;
  step: string;
  hint?: string;
  suffix?: string;
  id: string;
  /** plain-language пояснение термина (ⓘ рядом с подписью) */
  tooltip?: string;
}) {
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? String(value ?? "");

  const commit = () => {
    const n = parseFloat((draft ?? "").replace(",", "."));
    setDraft(null); // всегда возвращаемся к внешнему значению
    if (!Number.isFinite(n) || n === value) return;
    onCommit(n);
  };

  return (
    <div className="space-y-1">
      {label ? (
        <Label htmlFor={id} className="text-xs text-muted-foreground inline-flex items-center gap-1.5">
          {label}
          {tooltip ? <Hint text={tooltip} /> : null}
        </Label>
      ) : null}
      <div className="relative">
        <Input
          id={id}
          type="number"
          inputMode="decimal"
          step={step}
          className="num pr-9 h-8"
          value={text}
          onFocus={() => setDraft(text)} // захват текущего значения как черновик
          onBlur={commit}
          onKeyDown={(e) => e.key === "Enter" && commit()}
          onChange={(e) => setDraft(e.target.value)}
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
}
