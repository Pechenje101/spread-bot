import { NextRequest, NextResponse } from "next/server";

/**
 * Terminal access gate (opt-in).
 *
 * Set TERMINAL_TOKEN in the server environment to require a session cookie
 * for the page and EVERY /api route (incl. mutations: open/close/reset/
 * settings and the auto-trading tick). The cookie is issued by POST
 * /api/auth after a timing-safe token check and lives 30 days.
 *
 * Without TERMINAL_TOKEN the terminal stays open — that is the documented
 * "localhost single-user" mode; exposing it behind a proxy (Caddy) without
 * the token is explicitly NOT recommended (see README).
 *
 * NOTE: new pages must be added to the matcher below or they stay public.
 */
const COOKIE = "farb_term";

export function middleware(req: NextRequest) {
  const token = process.env.TERMINAL_TOKEN?.trim();
  if (!token) return NextResponse.next();
  // Логин-эндпоинт должен быть доступен ДО выдачи cookie — иначе замкнутый круг
  if (req.nextUrl.pathname === "/api/auth") return NextResponse.next();
  if (req.cookies.get(COOKIE)?.value === token) return NextResponse.next();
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
