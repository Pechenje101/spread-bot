import { NextRequest, NextResponse } from "next/server";
import { openPosition } from "@/lib/engine";
import { RATE_LIMITS, enforceRateLimit } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  const limited = enforceRateLimit(req, RATE_LIMITS.positions);
  if (limited) return limited;
  try {
    const body = await req.json().catch(() => ({}));
    const symbol = String(body?.symbol ?? "").trim();
    if (!symbol) return NextResponse.json({ ok: false, reason: "symbol required" }, { status: 400 });
    const res = await openPosition(symbol, { force: Boolean(body?.force) });
    return NextResponse.json(res, { status: res.ok ? 200 : 409 });
  } catch (e) {
    return NextResponse.json(
      { ok: false, reason: e instanceof Error ? e.message : "open failed" },
      { status: 500 }
    );
  }
}
