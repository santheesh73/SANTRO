// Every WebSocket event the REAL core sends must pass the app's own (generated) validator.
import isSantroEvent from "../../src/api.orig/events-validator.js";

const [base, token] = [process.argv[2], process.argv[3]];
const ws = new WebSocket(`${base.replace("http", "ws")}/events?token=${token}`);
const seen = new Map();
const bad = [];
ws.onmessage = (m) => {
  const event = JSON.parse(m.data);
  seen.set(event.type, (seen.get(event.type) ?? 0) + 1);
  if (!isSantroEvent(event)) bad.push({ type: event.type, errors: isSantroEvent.errors });
};
await new Promise((r) => (ws.onopen = r));
const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
const post = (path, body) =>
  fetch(`${base}${path}`, { method: "POST", headers, body: body && JSON.stringify(body) }).then((r) => r.json());
const session = await post("/sessions", { title: "validator" });
for (const content of ["what time is it?", "In one short sentence, what can you help me with?", "hello", "add buy milk to my todo list"]) {
  await post(`/sessions/${session.id}/messages`, { content });
  await new Promise((r) => setTimeout(r, 400));
}
const write = await post(`/sessions/${session.id}/messages`, { content: process.argv[4] });
await new Promise((r) => setTimeout(r, 800));
const pending = await fetch(`${base}/approvals?status=pending`, { headers }).then((r) => r.json());
for (const a of pending.items) await post(`/approvals/${a.id}`, { decision: "approve" });
await new Promise((r) => setTimeout(r, 800));
await post(`/sessions/${session.id}/messages`, { content: process.argv[5] });
await new Promise((r) => setTimeout(r, 800));
await post("/kill");
await post("/briefs/morning/run");
await new Promise((r) => setTimeout(r, 1500));
ws.close();
console.log(JSON.stringify({ types: Object.fromEntries(seen), invalid: bad.slice(0, 5), invalid_count: bad.length, write_run: write.run_id }, null, 1));
process.exit(bad.length ? 1 : 0);
