import { NextRequest, NextResponse } from "next/server";
import { db } from "@/lib/db";
import { getSettings, parseSymbols, computeAccount, serializeSettings } from "@/lib/engine";

export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  try {
    const s = await getSettings();
    const symbol = (req.nextUrl.searchParams.get("symbol") ?? parseSymbols(s)[0] ?? "ERA")
      .toUpperCase()
      .replace(/USDT$|USDC$|PERP$/, "");
    const [openPositions, closedPositions, samples] = await Promise.all([
      db.position.findMany({
        where: { mode: "demo", status: "open" },
        orderBy: { openedAt: "desc" },
      }),
      db.position.findMany({
        where: { mode: "demo", status: "closed" },
        orderBy: { closedAt: "desc" },
        take: 30,
      }),
      db.spreadSample.findMany({
        where: { symbol },
        orderBy: { createdAt: "desc" },
        take: 240,
      }),
    ]);
    const account = await computeAccount(s, 0);
    return NextResponse.json({
      settings: serializeSettings(s),
      symbols: parseSymbols(s),
      account,
      openPositions,
      closedPositions,
      samples: samples.reverse(),
    });
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "state failed" },
      { status: 500 }
    );
  }
}
