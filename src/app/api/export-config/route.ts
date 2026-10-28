import { NextResponse } from "next/server";
import { buildCliConfig } from "@/lib/engine";

export const dynamic = "force-dynamic";

/** Generate the JSON config for the local Python CLI bot (funding-arb). */
export async function GET() {
  const cfg = await buildCliConfig();
  return NextResponse.json({ ok: true, config: cfg });
}
