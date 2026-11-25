import { NextRequest, NextResponse } from "next/server";
import { VENUE_IDS, type VenueId } from "@/lib/venues";
import type { SymbolCatalogItem } from "@/lib/terminal-types";

export const dynamic = "force-dynamic";

/**
 * Каталог монет для выбора: пересечение перпетуалов двух выбранных бирж
 * с 24h объёмами (min по паре) и суточным изменением цены.
 * Только публичные рыночные эндпоинты, кэш ответа 10 минут.
 */

interface VenueTicker {
  base: string;
  volUsd: number;
  chgPct: number | null;
}

const FETCH_TIMEOUT_MS = 9000;
const CACHE_TTL_MS = 10 * 60_000;

const cache = new Map<string, { ts: number; items: SymbolCatalogItem[] }>();

function num(x: unknown): number {
  const v = typeof x === "number" ? x : parseFloat(String(x));
  return Number.isFinite(v) ? v : 0;
}

function baseOf(symbol: string): string {
  return symbol.toUpperCase().replace(/USDT$|USDC$|PERP$/, "");
}

async function fetchJson(url: string, init?: RequestInit): Promise<unknown> {
  const res = await fetch(url, {
    ...init,
    signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    cache: "no-store",
    headers: { accept: "application/json", ...(init?.headers ?? {}) },
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function tickersOf(venue: VenueId): Promise<VenueTicker[]> {
  switch (venue) {
    case "aster":
    case "binance": {
      const host = venue === "aster" ? "fapi.asterdex.com" : "fapi.binance.com";
      const j = (await fetchJson(`https://${host}/fapi/v1/ticker/24hr`)) as Array<{
        symbol?: string;
        quoteVolume?: string;
        priceChangePercent?: string;
      }>;
      return (Array.isArray(j) ? j : [])
        .filter((r) => typeof r.symbol === "string" && /USDT$/.test(r.symbol))
        .map((r) => ({
          base: baseOf(r.symbol!),
          volUsd: num(r.quoteVolume),
          chgPct: r.priceChangePercent !== undefined ? num(r.priceChangePercent) : null,
        }));
    }
    case "bybit": {
      const j = (await fetchJson(
        "https://api.bybit.com/v5/market/tickers?category=linear"
      )) as {
        result?: { list?: Array<{ symbol?: string; turnover24h?: string; price24hPcnt?: string }> };
      };
      return (j?.result?.list ?? [])
        .filter((r) => typeof r.symbol === "string" && /USDT$/.test(r.symbol))
        .map((r) => ({
          base: baseOf(r.symbol!),
          volUsd: num(r.turnover24h),
          chgPct: r.price24hPcnt !== undefined ? num(r.price24hPcnt) * 100 : null,
        }));
    }
    case "bitget": {
      const j = (await fetchJson(
        "https://api.bitget.com/api/v2/mix/market/tickers?productType=usdt-futures"
      )) as {
        data?: Array<{ symbol?: string; usdtVolume?: string; change24h?: string }>;
      };
      return (j?.data ?? [])
        .filter((r) => typeof r.symbol === "string" && /USDT$/.test(r.symbol))
        .map((r) => ({
          base: baseOf(r.symbol!),
          volUsd: num(r.usdtVolume),
          chgPct: r.change24h !== undefined ? num(r.change24h) * 100 : null,
        }));
    }
    case "okx": {
      const j = (await fetchJson(
        "https://www.okx.com/api/v5/market/tickers?instType=SWAP"
      )) as {
        data?: Array<{ instId?: string; volCcy24h?: string; last?: string; open24h?: string }>;
      };
      return (j?.data ?? [])
        .filter((r) => typeof r.instId === "string" && r.instId.endsWith("-USDT-SWAP"))
        .map((r) => {
          const last = num(r.last);
          const open = num(r.open24h);
          return {
            base: baseOf(r.instId!.replace("-USDT-SWAP", "")),
            // volCcy24h у SWAP — в базовой монете → умножаем на цену
            volUsd: num(r.volCcy24h) * last,
            chgPct: open > 0 ? ((last - open) / open) * 100 : null,
          };
        });
    }
    case "hyperliquid": {
      const j = (await fetchJson("https://api.hyperliquid.xyz/info", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ type: "metaAndAssetCtxs" }),
      })) as [
        { universe?: Array<{ name?: string }> },
        Array<{ dayNtlVlm?: string; markPx?: string; prevDayPx?: string }>,
      ];
      const universe = j?.[0]?.universe ?? [];
      const ctxs = j?.[1] ?? [];
      return universe
        .map((u, i) => {
          const c = ctxs[i] ?? {};
          const mark = num(c.markPx);
          const prev = num(c.prevDayPx);
          return {
            base: String(u.name ?? "").toUpperCase(),
            volUsd: num(c.dayNtlVlm),
            chgPct: prev > 0 ? ((mark - prev) / prev) * 100 : null,
          };
        })
        .filter((r) => r.base && !/-.+$/.test(r.base)); // только базовые тикеры
    }
    default:
      throw new Error(`unknown venue: ${venue}`);
  }
}

export async function GET(req: NextRequest) {
  const venueA = req.nextUrl.searchParams.get("venueA") ?? "";
  const venueB = req.nextUrl.searchParams.get("venueB") ?? "";
  if (
    !VENUE_IDS.includes(venueA as VenueId) ||
    !VENUE_IDS.includes(venueB as VenueId) ||
    venueA === venueB
  ) {
    return NextResponse.json(
      { ok: false, reason: "Выберите две разные биржи", items: [], venueA, venueB },
      { status: 400 }
    );
  }
  const a = venueA as VenueId;
  const b = venueB as VenueId;
  const key = [a, b].sort().join("|");

  const hit = cache.get(key);
  if (hit && Date.now() - hit.ts < CACHE_TTL_MS) {
    return NextResponse.json({
      ok: true,
      venueA,
      venueB,
      items: hit.items,
      cached: true,
    });
  }

  try {
    const [ra, rb] = await Promise.allSettled([tickersOf(a), tickersOf(b)]);
    if (ra.status === "rejected" && rb.status === "rejected") {
      const msgA = String((ra as PromiseRejectedResult).reason?.message ?? "");
      const msgB = String((rb as PromiseRejectedResult).reason?.message ?? "");
      throw new Error(`оба каталога недоступны: ${msgA}; ${msgB}`);
    }
    const ta: VenueTicker[] = ra.status === "fulfilled" ? ra.value : [];
    const tb: VenueTicker[] = rb.status === "fulfilled" ? rb.value : [];

    const mapA = new Map(ta.map((t) => [t.base, t]));
    const mapB = new Map(tb.map((t) => [t.base, t]));
    const items: SymbolCatalogItem[] = [];
    for (const [base, tA] of mapA) {
      const tB = mapB.get(base);
      if (!tB) continue; // монета должна торговаться на ОБОИХ биржах
      items.push({
        base,
        volUsd: Math.min(tA.volUsd, tB.volUsd),
        chgA: tA.chgPct,
        chgB: tB.chgPct,
      });
    }
    items.sort((x, y) => y.volUsd - x.volUsd);
    const capped = items.slice(0, 300);
    cache.set(key, { ts: Date.now(), items: capped });

    return NextResponse.json({
      ok: true,
      venueA,
      venueB,
      items: capped,
      partial: ra.status === "rejected" || rb.status === "rejected" ? true : undefined,
    });
  } catch (e) {
    return NextResponse.json(
      {
        ok: false,
        reason: e instanceof Error ? e.message : "каталог недоступен",
        venueA,
        venueB,
        items: [],
      },
      { status: 502 }
    );
  }
}
