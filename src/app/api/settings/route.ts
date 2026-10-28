import { NextRequest, NextResponse } from "next/server";
import { getSettings, updateSettings, serializeSettings, type UpdateSettingsInput } from "@/lib/engine";

export const dynamic = "force-dynamic";

export async function GET() {
  const s = await getSettings();
  return NextResponse.json({ settings: serializeSettings(s) });
}

export async function PUT(req: NextRequest) {
  try {
    const body = (await req.json()) as UpdateSettingsInput;
    const s = await updateSettings(body);
    return NextResponse.json({ ok: true, settings: serializeSettings(s) });
  } catch (e) {
    return NextResponse.json(
      { ok: false, error: e instanceof Error ? e.message : "update failed" },
      { status: 400 }
    );
  }
}
