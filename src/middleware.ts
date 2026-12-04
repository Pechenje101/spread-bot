import { NextRequest, NextResponse } from "next/server";
import { SESSION_COOKIE, readTerminalToken, verifySession } from "@/lib/auth-token";

/**
 * Terminal access gate (opt-in).
 *
 * Set TERMINAL_TOKEN in the server environment to require a session cookie
 * for the page and EVERY /api route (incl. mutations: open/close/reset/
 * settings and the auto-trading tick). The cookie is issued by POST
 * /api/auth after a timing-safe token check and lives 30 days.
 *
 * The cookie is NOT the token: it carries `<nonce>.<sid>` with
 * sid = HMAC-SHA256(TERMINAL_TOKEN, nonce), verified here through Web Crypto
 * because this file is bundled for the Edge runtime (see src/lib/auth-token.ts).
 *
 * Without TERMINAL_TOKEN the terminal stays open — that is the documented
 * "localhost single-user" mode; exposing it behind a proxy (Caddy) without
 * the token is explicitly NOT recommended (see README).
 *
 * NOTE: new pages must be added to the matcher below or they stay public.
 */

export async function middleware(req: NextRequest) {
  const token = readTerminalToken();
  if (!token) return NextResponse.next();
  // Логин-эндпоинт должен быть доступен ДО выдачи cookie — иначе замкнутый круг
  if (req.nextUrl.pathname === "/api/auth") return NextResponse.next();
  if (await verifySession(req.cookies.get(SESSION_COOKIE)?.value, token)) {
    return NextResponse.next();
  }
  if (req.nextUrl.pathname.startsWith("/api/")) {
    return NextResponse.json(
      { ok: false, reason: "unauthorized — войдите через /auth" },
      { status: 401, headers: { "Cache-Control": "no-store" } }
    );
  }
  const url = req.nextUrl.clone();
  url.pathname = "/auth";
  url.search = "";
  return NextResponse.redirect(url);
}

export const config = {
  matcher: ["/", "/api/:path*"],
};
