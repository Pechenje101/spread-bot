import { NextRequest, NextResponse } from "next/server";
import { db } from "@/lib/db";
import { getSettings, parseSymbols, computeAccount, serializeSettings } from "@/lib/engine";

export const dynamic = "force-dynamic";

const SAMPLES_PER_SYMBOL = 90; // история для спарклайнов скринера

export async function GET(req: NextRequest) {
  try {
    const s = await getSettings();
    const symbols = parseSymbols(s);
    const symbolParam = req.nextUrl.searchParams.get("symbol");

    // с symbol — полная история одной монеты (график монитора, 240 точек);
    // без symbol — компактная история по ВСЕМ монетам (спарклайны скринера)
    let samples;
    if (symbolParam) {
      const symbol = symbolParam
        .toUpperCase()
        .replace(/USDT$|USDC$|PERP$/, "");
      samples = await db.spreadSample.findMany({
        where: { symbol },
        orderBy: { createdAt: "desc" },
        take: 240,
      });
      samples = samples.reverse();
    } else {
      const perSymbol = await Promise.all(
        symbols.map((sym) =>
          db.spreadSample.findMany({
            where: { symbol: sym },
            orderBy: { createdAt: "desc" },
            take: SAMPLES_PER_SYMBOL,
          })
        )
      );
      samples = perSymbol
        .flat()
        .sort((a, b) => a.createdAt.getTime() - b.createdAt.getTime());
    }

    const [openPositions, closedPositions] = await Promise.all([
      db.position.findMany({
        where: { mode: "demo", status: "open" },
        orderBy: { openedAt: "desc" },
      }),
      db.position.findMany({
        where: { mode: "demo", status: "closed" },
        orderBy: { closedAt: "desc" },
        take: 30,
      }),
    ]);
    const account = await computeAccount(s, 0);
    return NextResponse.json({
      settings: serializeSettings(s),
      symbols,
      account,
      openPositions,
      closedPositions,
      samples,
    });
  } catch (e) {
    return NextResponse.json(
      { error: e instanceof Error ? e.message : "state failed" },
      { status: 500 }
    );
  }
}
