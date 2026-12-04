/**
 * Live WS quotes for the terminal — socket.io client of the quotes-ws
 * mini-service (port 3030 via the preview-only `?XTransformPort=` route —
 * see Caddyfile.preview; the production Caddyfile does not have it).
 *
 * The service subscribes to public exchange WS streams and maintains L2
 * books; this client keeps a local mirror and exposes a React hook.
 * Nothing here touches private APIs. When the service is down or a book is
 * stale the terminal silently falls back to the REST tick — this layer is
 * a freshness accelerator, not a dependency.
 */
"use client";

import { useEffect, useReducer } from "react";
import { io, type Socket } from "socket.io-client";
import type { Book } from "./venues";

export interface LiveBookEntry {
  book: Book;
  tsMs: number; // service recv time of the last exchange update
  localMs: number; // local recv time
}

export interface LiveVenueStatus {
  connected: boolean;
  status: string;
  connects: number;
  lastError: string;
  bases: Record<string, { synced: boolean; ageMs: number | null; msgs: number; disabled: boolean }>;
}

export const WS_BOOK_MAX_AGE_MS = 10_000;
const FLUSH_MS = 250;

type Listener = () => void;

function keyOf(venue: string, base: string): string {
  return `${venue}|${base}`;
}

class LiveQuotesStore {
  private socket: Socket | null = null;
  private connecting = false;
  private sentKeys = new Set<string>();
  private wantedKeys = new Map<string, number>();
  books = new Map<string, LiveBookEntry>();
  status = new Map<string, LiveVenueStatus>();
  connected = false;
  lastStatusMs = 0;
  private listeners = new Set<Listener>();
  private flushTimer: ReturnType<typeof setInterval> | null = null;
  private dirty = false;

  /** Register a listener; returns unsubscribe. */
  onChange(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  /** Subscribe (refcounted) and keep the server in sync. Returns unsubscribe. */
  ensure(venues: string[], bases: string[]): () => void {
    const cleanVenues = [...new Set(venues.map((v) => v.toLowerCase()).filter(Boolean))];
    const cleanBases = [
      ...new Set(
        bases
          .map((b) => b.toUpperCase().replace(/USDT$|USDC$|PERP$/, "").trim())
          .filter((b) => /^[A-Z0-9]{1,12}$/.test(b))
      ),
    ];
    const keys = new Set<string>();
    for (const v of cleanVenues) for (const b of cleanBases) keys.add(keyOf(v, b));
    for (const k of keys) this.wantedKeys.set(k, (this.wantedKeys.get(k) ?? 0) + 1);

    this.connect();
    // diff against what the server currently thinks we subscribed to
    const added: string[] = [];
    for (const k of keys) {
      if (!this.sentKeys.has(k)) {
        this.sentKeys.add(k);
        added.push(k);
      }
    }
    const removed: string[] = [];
    for (const k of [...this.sentKeys]) {
      if (!keys.has(k)) {
        removed.push(k);
        this.sentKeys.delete(k);
        this.books.delete(k); // do not show stale data after a change
      }
    }
    if (added.length || removed.length) this.applySubscription(removed, added);

    return () => {
      const drop: string[] = [];
      for (const k of keys) {
        const n = (this.wantedKeys.get(k) ?? 1) - 1;
        if (n <= 0) {
          this.wantedKeys.delete(k);
          if (this.sentKeys.has(k)) {
            this.sentKeys.delete(k);
            this.books.delete(k);
            drop.push(k);
          }
        } else {
          this.wantedKeys.set(k, n);
        }
      }
      if (drop.length) this.applySubscription(drop, undefined);
    };
  }

  private connect(): void {
    if (this.socket || this.connecting) return;
    this.connecting = true;
    const socket = io("/?XTransformPort=3030", {
      path: "/",
      transports: ["websocket", "polling"],
      reconnection: true,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 10_000,
      timeout: 10_000,
    });
    socket.on("connect", () => {
      this.socket = socket;
      this.connecting = false;
      this.connected = true;
      this.touch();
      // (re)subscribe everything wanted on (re)connect
      this.sentKeys = new Set(this.wantedKeys.keys());
      this.applySubscription([], [...this.sentKeys]);
    });
    socket.on("disconnect", () => {
      this.connected = false;
      this.touch();
    });
    socket.on("books", (data: { books: Record<string, { bids: [number, number][]; asks: [number, number][]; tsMs: number }> }) => {
      if (!data?.books) return;
      for (const [k, raw] of Object.entries(data.books)) {
        if (!raw || !raw.bids?.length || !raw.asks?.length) {
          this.books.delete(k);
          continue;
        }
        this.books.set(k, {
          book: { bids: raw.bids, asks: raw.asks },
          tsMs: raw.tsMs,
          localMs: Date.now(),
        });
      }
      this.touch();
    });
    socket.on("status", (data: { venues: Record<string, LiveVenueStatus> }) => {
      if (!data?.venues) return;
      this.status = new Map(Object.entries(data.venues));
      this.lastStatusMs = Date.now();
      this.touch();
    });
    this.socket = socket;
  }

  private applySubscription(remove: string[] | undefined, add: string[] | undefined): void {
    const s = this.socket;
    if (!s?.connected) return; // (re)subscribe happens on connect
    if (remove?.length) {
      const byVenue = new Map<string, string[]>();
      for (const k of remove) {
        const [v, b] = k.split("|");
        byVenue.set(v, [...(byVenue.get(v) ?? []), b]);
      }
      for (const [v, bs] of byVenue) s.emit("unsubscribe", { venues: [v], bases: bs });
    }
    if (add?.length) {
      const byVenue = new Map<string, string[]>();
      for (const k of add) {
        const [v, b] = k.split("|");
        byVenue.set(v, [...(byVenue.get(v) ?? []), b]);
      }
      for (const [v, bs] of byVenue) s.emit("subscribe", { venues: [v], bases: bs });
    }
  }

  private touch(): void {
    this.dirty = true;
    if (this.flushTimer) return;
    this.flushTimer = setInterval(() => {
      if (!this.dirty) return;
      this.dirty = false;
      for (const fn of this.listeners) fn();
    }, FLUSH_MS);
  }

  bookFor(venue: string, base: string, maxAgeMs = WS_BOOK_MAX_AGE_MS): LiveBookEntry | undefined {
    const e = this.books.get(keyOf(venue.toLowerCase(), base.toUpperCase()));
    if (!e) return undefined;
    if (Date.now() - e.localMs > maxAgeMs) return undefined;
    return e;
  }

  venueStatus(venue: string): LiveVenueStatus | undefined {
    return this.status.get(venue.toLowerCase());
  }
}

export const liveQuotes = new LiveQuotesStore();

/** Subscribe to live books and re-render (max ~4 Hz) on updates. */
export function useLiveQuotes(venues: string[], bases: string[]): number {
  const [, force] = useReducer((x: number) => x + 1, 0);
  const vKey = venues.map((v) => v.toLowerCase()).sort().join(",");
  const bKey = bases.map((b) => b.toUpperCase()).sort().join(",");
  useEffect(() => liveQuotes.onChange(force), []);
  useEffect(() => {
    return liveQuotes.ensure(vKey.split(",").filter(Boolean), bKey.split(",").filter(Boolean));
  }, [vKey, bKey]);
  return 0;
}
