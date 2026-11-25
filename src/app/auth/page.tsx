"use client";

import { useState } from "react";

/**
 * Login page for the TERMINAL_TOKEN gate (src/middleware.ts).
 * POST /api/auth exchanges the key for an HttpOnly cookie, then the
 * browser is sent back to the terminal.
 */
export default function AuthPage() {
  const [token, setToken] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      const res = await fetch("/api/auth", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ token }),
      });
      const j = (await res.json().catch(() => ({}))) as { ok?: boolean; reason?: string };
      if (res.ok && j.ok) {
        window.location.replace("/");
        return;
      }
      setErr(j.reason || "Не удалось войти");
    } catch {
      setErr("Сеть недоступна");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="min-h-screen flex items-center justify-center bg-zinc-950 p-4">
      <form
        onSubmit={submit}
        className="w-full max-w-sm space-y-4 rounded-lg border border-zinc-800 bg-zinc-900 p-6"
      >
        <h1 className="text-lg font-semibold text-zinc-100">Доступ к терминалу</h1>
        <p className="text-sm text-zinc-400">
          Терминал защищён ключом доступа (TERMINAL_TOKEN). Введите ключ, чтобы продолжить.
        </p>
        <input
          autoFocus
          type="password"
          autoComplete="current-password"
          value={token}
          onChange={(e) => setToken(e.target.value)}
          placeholder="Ключ доступа"
          className="w-full rounded-md border border-zinc-700 bg-zinc-950 px-3 py-2 text-sm text-zinc-100 outline-none focus:border-zinc-500"
        />
        {err && <p className="text-sm text-red-400">{err}</p>}
        <button
          type="submit"
          disabled={busy || !token.trim()}
          className="w-full rounded-md bg-zinc-100 py-2 text-sm font-medium text-zinc-900 disabled:opacity-50"
        >
          {busy ? "Проверка…" : "Войти"}
        </button>
      </form>
    </main>
  );
}
