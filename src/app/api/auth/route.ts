import { NextRequest, NextResponse } from "next/server";
import { timingSafeEqual } from "crypto";

export const dynamic = "force-dynamic";

/**
 * Exchange a terminal access token for an HttpOnly session cookie
 * (checked by src/middleware.ts). The token itself never reaches the
 * browser's JavaScript — only the derived cookie does.
 */

const COOKIE = "farb_term";
const MAX_AGE_SEC = 60 * 60 * 24 * 30; // 30 days
const NO_STORE = { "Cache-Control": "no-store" };

function sameToken(a: string, b: string): boolean {
  const ba = Buffer.from(a, "utf8");
  const bb = Buffer.from(b, "utf8");
  return ba.length === bb.length && timingSafeEqual(ba, bb);
}

function isHttps(req: NextRequest): boolean {
  return req.nextUrl.protocol === "https:" || req.headers.get("x-forwarded-proto") === "https";
}

export async function POST(req: NextRequest) {
  const token = process.env.TERMINAL_TOKEN?.trim();
  if (!token) {
    return NextResponse.json(
      { ok: false, reason: "TERMINAL_TOKEN не задан на сервере — авторизация отключена" },
      { status: 400, headers: NO_STORE }
    );
  }
  const body = await req.json().catch(() => ({}));
  const supplied = typeof body?.token === "string" ? body.token.trim() : "";
  if (!supplied || !sameToken(supplied, token)) {
    return NextResponse.json({ ok: false, reason: "Неверный ключ доступа" }, { status: 401, headers: NO_STORE });
  }
  const res = NextResponse.json({ ok: true }, { headers: NO_STORE });
  res.cookies.set(COOKIE, token, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps(req),
    path: "/",
    maxAge: MAX_AGE_SEC,
  });
  return res;
}

/** Logout: drop the session cookie. */
export async function DELETE() {
  const res = NextResponse.json({ ok: true }, { headers: NO_STORE });
  res.cookies.set(COOKIE, "", { httpOnly: true, sameSite: "lax", path: "/", maxAge: 0 });
  return res;
}
