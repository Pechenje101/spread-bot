import { NextResponse } from "next/server";
import { db } from "@/lib/db";
import { getSettings } from "@/lib/engine";

export const dynamic = "force-dynamic";

/** Reset the demo environment: wipe demo positions and spread samples.
 * Balance is derived, so it returns to the starting value automatically. */
export async function POST() {
  try {
    await getSettings(); // ensure singleton exists
    const [pos, samples] = await Promise.all([
      db.position.deleteMany({ where: { mode: "demo" } }),
      db.spreadSample.deleteMany({}),
    ]);
    return NextResponse.json({ ok: true, deletedPositions: pos.count, deletedSamples: samples.count });
  } catch (e) {
    return NextResponse.json(
      { ok: false, error: e instanceof Error ? e.message : "reset failed" },
      { status: 500 }
    );
  }
}
