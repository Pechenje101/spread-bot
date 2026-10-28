"use client";

import { useState } from "react";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Button } from "@/components/ui/button";
import { Copy, FileJson } from "lucide-react";
import { toast } from "sonner";

export function ExportConfigDialog() {
  const [json, setJson] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/export-config");
      const j = await res.json();
      if (!j.ok) throw new Error("не удалось собрать конфиг");
      setJson(JSON.stringify(j.config, null, 2));
    } catch (e) {
      toast.error(e instanceof Error ? e.message : "Ошибка экспорта");
    } finally {
      setLoading(false);
    }
  };

  const copy = async () => {
    if (!json) return;
    try {
      await navigator.clipboard.writeText(json);
      toast.success("Конфиг скопирован в буфер обмена");
    } catch {
      toast.error("Не удалось скопировать — выделите текст вручную");
    }
  };

  return (
    <Dialog>
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" className="gap-1.5" onClick={load}>
          {loading ? null : <FileJson className="h-3.5 w-3.5" />}
          Конфиг для CLI-бота
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Конфиг для локального CLI-бота</DialogTitle>
          <DialogDescription>
            Текущие настройки терминала в формате funding-arb. Сохраните как{" "}
            <code className="text-xs bg-muted px-1 rounded">config.json</code> рядом с{" "}
            <code className="text-xs bg-muted px-1 rounded">scripts/cli/spread_trade.py</code> и запустите
            раннер — режим (demo/real) и все пороги подставлены автоматически.
          </DialogDescription>
        </DialogHeader>
        <pre className="terminal-scroll max-h-[55vh] overflow-auto rounded-md bg-muted/50 p-3 text-xs num leading-relaxed">
          {json ?? "Загрузка…"}
        </pre>
        <div className="flex justify-end">
          <Button size="sm" onClick={copy} disabled={!json}>
            <Copy className="h-3.5 w-3.5" />
            Скопировать JSON
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
