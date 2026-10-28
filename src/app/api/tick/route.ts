import { NextRequest, NextResponse } from "next/server";
import { tick } from "@/lib/engine";

export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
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
