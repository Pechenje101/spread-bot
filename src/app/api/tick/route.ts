import { NextRequest, NextResponse } from "next/server";
import { tick } from "@/lib/engine";
import { RATE_LIMITS, enforceRateLimit } from "@/lib/rate-limit";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  const limited = enforceRateLimit(req, RATE_LIMITS.tick);
  if (limited) return limited;
  try {
    const body = await req.json().catch(() => ({}));
    const activeSymbol = typeof body?.activeSymbol === "string" ? body.activeSymbol : undefined;
    const result = await tick(activeSymbol);
    return NextResponse.json(result);
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "tick failed" },
      { status: 500 }
    );
  }
}
