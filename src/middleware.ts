import { NextRequest, NextResponse } from "next/server";
import {
  MISSING_TOKEN_MESSAGE,
  SESSION_COOKIE,
  readTerminalToken,
  verifySession,
} from "@/lib/auth-token";

/**
 * Terminal access gate (opt-in in dev, mandatory in production).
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
 * "localhost single-user" mode for development; a warning is logged on the
 * first request. In production a missing token refuses every request here
 * (503), and the server refuses to start at all (src/instrumentation.ts).
 * Exposing the terminal behind a proxy (Caddy) without the token is
 * explicitly NOT recommended (see README).
 *
 * NOTE: the matcher below is an ALLOWLIST. Everything is gated except the
 * login endpoint, the login page, Next's static/image assets and the favicon.
 * /api/auth never reaches this function, so it must not be checked here; a new
 * public route must be added to the matcher on purpose.
 */

/** Предупреждение про открытый режим печатается один раз на процесс. */
let warnedOpenAccess = false;

export async function middleware(req: NextRequest) {
  const token = readTerminalToken();
  if (!token) {
    if (process.env.NODE_ENV === "production") {
      // fail closed: в production открытого режима нет
      return NextResponse.json(
        { ok: false, reason: MISSING_TOKEN_MESSAGE },
        { status: 503, headers: { "Cache-Control": "no-store" } }
      );
    }
    if (!warnedOpenAccess) {
      warnedOpenAccess = true;
      console.warn(
        "[terminal] TERMINAL_TOKEN не задан — терминал открыт без пароля " +
          "(режим localhost для одного пользователя). Для production задайте: " +
          "openssl rand -hex 32"
      );
    }
    return NextResponse.next();
  }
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
  matcher: ["/((?!api/auth|_next/static|_next/image|favicon.ico|auth).*)"],
};
