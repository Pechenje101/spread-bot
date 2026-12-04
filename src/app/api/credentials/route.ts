import { NextRequest, NextResponse } from "next/server";
import { spawn } from "child_process";
import { existsSync } from "fs";
import path from "path";
import { RATE_LIMITS, enforceRateLimit } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

/**
 * Read-only credential status bridge.
 *
 * Spawns the local Python script (same machine, same user as the trading CLI)
 * and returns per-venue key PRESENCE — never the values. Secret-kind keys are
 * reported as booleans only; identifier-kind keys carry a short fingerprint
 * ("ABCD…1234") minted inside the script. Nothing here accepts writes: keys
 * are imported on the machine via scripts/cli/setup_credentials.py.
 */

const REPO_ROOT = path.join(process.cwd(), "funding-arb-upstream");
const SCRIPT = path.join(REPO_ROOT, "scripts", "cli", "credential_status.py");

const CACHE_TTL_MS = 30_000;
let cache: { at: number; body: unknown } | null = null;

function runStatusScript(): Promise<string> {
  return new Promise((resolve, reject) => {
    const bin = process.env.FARB_PYTHON || "python3";
    const child = spawn(bin, [SCRIPT], {
      cwd: REPO_ROOT,
      timeout: 12_000,
      env: { ...process.env, PYTHONUNBUFFERED: "1" },
    });
    let out = "";
    let err = "";
    child.stdout.on("data", (d) => (out += String(d)));
    child.stderr.on("data", (d) => (err += String(d)));
    child.on("error", (e) =>
      reject(
        new Error(
          (e as NodeJS.ErrnoException).code === "ENOENT" ? "python-not-found" : String(e)
        )
      )
    );
    child.on("close", (code, signal) => {
      if (code === 0 && out.trim()) resolve(out);
      else reject(new Error(signal ? `killed (${signal})` : err.trim() || `exit ${code}`));
    });
  });
}

export async function GET(req: NextRequest) {
  const limited = enforceRateLimit(req, RATE_LIMITS.credentials);
  if (limited) return limited;

  // answers must never be cached anywhere between the script and the browser
  const headers = { "Cache-Control": "no-store" };
  const force = req.nextUrl.searchParams.get("refresh") === "1";

  if (!existsSync(SCRIPT)) {
    return NextResponse.json(
      {
        ok: false,
        reason:
          "Скрипт статуса не найден: ожидается репозиторий funding-arb-upstream рядом с веб-терминалом (funding-arb-upstream/scripts/cli/credential_status.py).",
      },
      { status: 200, headers }
    );
  }

  if (!force && cache && Date.now() - cache.at < CACHE_TTL_MS) {
    return NextResponse.json(cache.body, { headers });
  }

  try {
    const raw = await runStatusScript();
    const body = JSON.parse(raw);
    cache = { at: Date.now(), body };
    return NextResponse.json(body, { headers });
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    return NextResponse.json(
      {
        ok: false,
        reason: msg.includes("python-not-found")
          ? "python3 не найден на машине с терминалом — установите Python 3 для чтения статуса ключей."
          : `Не удалось получить статус ключей: ${msg.slice(0, 300)}`,
      },
      { status: 200, headers }
    );
  }
}
