import { NextRequest, NextResponse } from "next/server";
import { timingSafeEqual } from "crypto";
import {
  SESSION_COOKIE,
  SESSION_MAX_AGE_SEC,
  createSession,
  readTerminalToken,
} from "@/lib/auth-token";

export const dynamic = "force-dynamic";

/**
 * Exchange a terminal access token for an HttpOnly session cookie
 * (checked by src/middleware.ts). The token itself never reaches the
 * browser's JavaScript — and never the cookie either: the cookie carries
 * `<nonce>.<sid>` with sid = HMAC-SHA256(token, nonce) (src/lib/auth-token.ts).
 *
 * This handler runs in the Node runtime, so the supplied token is compared
 * with node:crypto timingSafeEqual on equal-length buffers. The cookie is
 * minted and verified with Web Crypto so the Edge-bundled middleware can
 * check it with the very same module.
 */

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
  const token = readTerminalToken();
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
  const session = await createSession(token);
  const res = NextResponse.json({ ok: true }, { headers: NO_STORE });
  res.cookies.set(SESSION_COOKIE, session.cookieValue, {
    httpOnly: true,
    sameSite: "lax",
    secure: isHttps(req),
    path: "/",
    maxAge: SESSION_MAX_AGE_SEC,
  });
  return res;
}

/** Logout: drop the session cookie. */
export async function DELETE() {
  const res = NextResponse.json({ ok: true }, { headers: NO_STORE });
  res.cookies.set(SESSION_COOKIE, "", { httpOnly: true, sameSite: "lax", path: "/", maxAge: 0 });
  return res;
}
