import { describe, expect, it } from "vitest";
import { config } from "../../middleware";

/**
 * Матчер middleware — разрешающий список: шлюз стоит на всём, кроме логина,
 * страницы входа, статики Next и иконки. Строка-матчер разворачивается в
 * регулярку так же, как это делает Next.js: ^<матчер>$.
 */
const matchers = config.matcher as string[];
const rx = new RegExp(`^${matchers[0]}$`);

const gated = [
  "/",
  "/api/__probe",
  "/api/tick",
  "/api/positions/open",
  "/settings",
  "/logo.svg",
  "/robots.txt",
];
const open = ["/api/auth", "/auth", "/_next/static/chunks/main.js", "/_next/image", "/favicon.ico"];

describe("middleware matcher — шлюз по умолчанию", () => {
  it("матчер один и он закрывает всё, кроме разрешённого", () => {
    expect(matchers).toHaveLength(1);
  });

  it.each(gated)("закрыт без куки: %s", (path) => {
    expect(rx.test(path)).toBe(true);
  });

  it.each(open)("открыт: %s", (path) => {
    expect(rx.test(path)).toBe(false);
  });
});
