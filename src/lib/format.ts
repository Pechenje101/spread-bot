/** Shared formatting helpers for the terminal UI. */

export function fmtPx(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  const abs = Math.abs(x);
  if (abs === 0) return "0";
  if (abs < 0.001) return x.toFixed(7);
  if (abs < 0.1) return x.toFixed(6);
  if (abs < 1) return x.toFixed(5);
  if (abs < 100) return x.toFixed(4);
  return x.toFixed(2);
}

export function fmtUsd(x: number | null | undefined, digits = 2): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  return x.toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtPct(x: number | null | undefined, digits = 3): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  return (x > 0 ? "+" : "") + x.toFixed(digits) + "%";
}

export function fmtQty(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return "—";
  if (x >= 1000) return x.toLocaleString("ru-RU", { maximumFractionDigits: 0 });
  if (x >= 1) return x.toFixed(2);
  return x.toFixed(3);
}

export function fmtTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
  } catch {
    return "—";
  }
}

export function fmtDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("ru-RU", {
      day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  } catch {
    return "—";
  }
}
