/**
 * Isolated VenueStream test: aster + bybit for one symbol, prints sync state.
 * Usage: bun run debug-venue.ts aster SOL
 */
import { VenueStream, type VenueId } from "./venues";

const venue = (process.argv[2] ?? "aster") as VenueId;
const base = (process.argv[3] ?? "SOL").toUpperCase();

const s = new VenueStream(venue, "USDT");
s.addBases([base]);
s.start();

let lastMsgs = -1;
const timer = setInterval(() => {
  const st = s.status2();
  const b = st.bases[base];
  const book = s.getBook(base, 60_000);
  const bb = book?.bids?.[0]?.[0];
  const ba = book?.asks?.[0]?.[0];
  console.log(
    `${venue} ${base}: status=${st.status} synced=${b?.synced} msgs=${b?.msgs} (Δ${b && lastMsgs >= 0 ? b.msgs - lastMsgs : "?"}) bb/ba=${bb}/${ba} err=${st.lastError.slice(0, 80)}`
  );
  lastMsgs = b?.msgs ?? 0;
}, 2000);

setTimeout(() => {
  clearInterval(timer);
  s.stop();
  process.exit(0);
}, 14_000);
