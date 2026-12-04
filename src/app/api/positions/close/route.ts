import { NextRequest, NextResponse } from "next/server";
import { closePosition } from "@/lib/engine";
import { RATE_LIMITS, enforceRateLimit } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

const REASONS = ["signal", "manual", "stoploss", "maxhold"] as const;
type Reason = (typeof REASONS)[number];

export async function POST(req: NextRequest) {
  const limited = enforceRateLimit(req, RATE_LIMITS.positions);
  if (limited) return limited;
  try {
    const body = await req.json().catch(() => ({}));
    const id = String(body?.id ?? "").trim();
    const reason: Reason = REASONS.includes(body?.reason) ? body.reason : "manual";
    if (!id) return NextResponse.json({ ok: false, reason: "id required" }, { status: 400 });
    const res = await closePosition(id, reason);
    return NextResponse.json(res, { status: res.ok ? 200 : 409 });
  } catch (e) {
    return NextResponse.json(
      { ok: false, reason: e instanceof Error ? e.message : "close failed" },
      { status: 500 }
    );
  }
}
