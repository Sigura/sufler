import { el, node, patch, send, underHeader } from "./common.js";
import type { Message, Part } from "./common.js";

interface Delay { last: number | null; median: number | null; worst: number | null; count: number }

interface Rate { last_minute: number; average: number }

interface Model { stage: string; provider: string; model: string; calls: number; errors: number; tokens: number }

interface Lookup { t: string; query: string; results: { path: string; line: number; close: number }[]; tile: string | null; title: string }

interface TileDebug {
  id: string; title: string; size: string | null; penalty: number; muted: boolean; pinned: boolean;
  signals: { t: string; why: string; close?: number }[]; sizes: { t: string; size: string; why: string }[];
}

// The debug panel: closed at the start of every call, opened only by you. The hub sends its
// numbers while it is open, with the history of the tile last under the pointer.
const debug = el<HTMLElement>("debug");

let debugOpen = false;

let debugTile: string | null = null;

function setDebug(open: boolean): void {
  debugOpen = open;
  debug.hidden = !open;
  el("debug_open").classList.toggle("on", open);
  if (open) {
    debug.style.top = underHeader();
    debug.replaceChildren(node("div", "none", "Waiting for the numbers."));
  }
  send({ type: "debug", on: open });
  if (open && debugTile) send({ type: "debug_tile", tile: debugTile });
}

function table(head: string[], rows: (string | number | null)[][]): HTMLElement {
  const made = node("table", "");
  const top = node("tr", "");
  for (const h of head) top.append(node("th", "", h));
  made.append(top);
  for (const r of rows) {
    const row = node("tr", "");
    for (const cell of r) row.append(node("td", "", cell === null ? "-" : String(cell)));
    made.append(row);
  }
  return made;
}

function tileDebug(t: TileDebug): HTMLElement {
  const part = node("div", "");
  const state = [t.size ?? "gone", `penalty ${t.penalty}`, t.muted ? "muted" : "", t.pinned ? "pinned" : ""];
  part.append(node("div", "", [t.id, t.title, ...state].filter(Boolean).join(" · ")));
  part.append(table(["Time", "Signal", "Closeness"], t.signals.map((s) => [s.t, s.why, s.close ?? null])));
  part.append(table(["Time", "Size", "Why"], t.sizes.map((s) => [s.t, s.size, s.why])));
  return part;
}

export function showDebug(m: Message): void {
  if (!debugOpen) return;
  const d = m.delays as Record<string, Delay>;
  const delay = (name: string, x: Delay) => [name, x.last, x.median, x.worst];
  const s = m.speech as { option: string; pieces: Rate; waiting: number };
  const rate = (name: string, x: Rate) => [name, x.last_minute, x.average];
  const lookups = (m.lookups as Lookup[]).slice().reverse();
  const tile = m.tile as TileDebug | undefined;
  // The numbers come every second: a section is rebuilt only when its numbers changed.
  const parts: Part[] = [];
  const section = (title: string, sig: unknown, make: () => HTMLElement) => parts.push(
    { key: `head:${title}`, sig: title, make: () => node("h3", "", title) },
    { key: title, sig: JSON.stringify(sig), make },
  );
  const tableSection = (title: string, head: string[], rows: (string | number | null)[][]) =>
    section(title, [head, rows], () => table(head, rows));
  tableSection("Delays (ms)", ["", "Last", "Median", "Worst"], [
    delay("Phrase end to text", d.speech),
    delay("Text to outline", d.outline),
    delay("Click to details", d.details),
    delay("Text to translation", d.translation),
  ]);
  tableSection("Speech", ["Option", "Pieces per minute", "Pieces waiting"], [[s.option || "none", s.pieces.last_minute, s.waiting]]);
  tableSection(
    "Models",
    ["Stage", "Provider", "Model", "Calls", "Errors", "Tokens"],
    (m.models as Model[]).map((x) => [x.stage, x.provider, x.model, x.calls, x.errors, x.tokens]),
  );
  tableSection("Per minute", ["", "Last minute", "Call average"], [
    rate("Embeddings", m.embeddings as Rate),
    rate("Searches", m.searches as Rate),
  ]);
  if (lookups.length) {
    tableSection("Last lookups", ["Time", "Query", "Results", "Tile"], lookups.map((l) => [
      l.t,
      l.query,
      l.results.map((r) => `${r.path}:${r.line} ${r.close}`).join("\n"),
      l.tile ? `${l.tile} ${l.title}` : null,
    ]));
  } else section("Last lookups", null, () => node("div", "none", "No lookup yet."));
  section("Tile under the pointer", tile ?? null, () => (tile ? tileDebug(tile) : node("div", "none", "Point at a tile.")));
  patch(debug, parts);
}

export function toggleDebug(): void {
  setDebug(!debugOpen);
}

export function closeDebug(): void {
  if (debugOpen) setDebug(false);
}

export function resetDebug(): void {
  closeDebug();
  debugTile = null;
}

// The panel keeps the last tile pointed at when the pointer leaves the tiles.
export function pointedAt(id: string): void {
  if (id === debugTile) return;
  debugTile = id;
  if (debugOpen) send({ type: "debug_tile", tile: id });
}
