/**
 * Dev test client for quotes-ws: subscribes to a venue pair + symbol,
 * prints book/status flow for ~15 s. Usage: bun run test-client.ts [base]
 */
import { io } from "socket.io-client";

const base = (process.argv[2] ?? "ERA").toUpperCase();
const venues = ["aster", "bybit"];

const socket = io("http://127.0.0.1:3030", { transports: ["websocket"] });
let bookCount = 0;
let lastLog = 0;

socket.on("connect", () => {
  console.log("[client] connected", socket.id);
  socket.emit("subscribe", { venues, bases: [base] });
});

socket.on("books", (data: { books: Record<string, any>; ts: number }) => {
  for (const [key, book] of Object.entries(data.books)) {
    if (!book) continue;
    bookCount += 1;
    if (Date.now() - lastLog > 2000) {
      lastLog = Date.now();
      const bb = book.bids?.[0]?.[0];
      const ba = book.asks?.[0]?.[0];
      console.log(`[client] ${key} bb/ba=${bb}/${ba} levels=${book.bids?.length}/${book.asks?.length} msgs=${book.msgs} total=${bookCount}`);
    }
  }
});

socket.on("status", (data: { venues: Record<string, any> }) => {
  for (const [v, st] of Object.entries(data.venues)) {
    const b = st.bases?.[base];
    console.log(`[client] status ${v}: ${st.status} synced=${b?.synced} msgs=${b?.msgs}`);
  }
});

setTimeout(async () => {
  const res = await fetch("http://127.0.0.1:3031/books?venues=aster,bybit&bases=" + base);
  const j = await res.json();
  console.log("[client] /books:", JSON.stringify(j).slice(0, 400));
  console.log(`[client] done, received ${bookCount} book events`);
  socket.disconnect();
  process.exit(0);
}, 15_000);
