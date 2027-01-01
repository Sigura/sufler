// The bare page: a view of the hub's event log. Meeting text is untrusted, so it only ever
// reaches the screen through textContent. During the call it shows no phrase of the talk
// (win-17): the transcript appears only in the view after the meeting.

import { closeDebug, pointedAt, resetDebug, showDebug, toggleDebug } from "./debug.js";
import { resetDone, showDone, showRated, showVoice } from "./done.js";
import { codingKey, inCodingView, onViewChange, resetCoding, showCodeButtons, showCoding, streamCoding } from "./coding.js";
import { el, inMeeting, node, patch, send, setInMeeting, setSocket, underHeader } from "./common.js";
import type { Message } from "./common.js";

interface Section { id: number; title: string; level: number; open: boolean; grey: boolean; t: string; phrases: number; lines: string[] }
interface Tile { id: string; group: string; size: string; title: string; line: string; points: string[]; source: string }
interface Details { explain: string; example: string; sources: { path: string; title: string }[]; diagram?: string }

const ALERT_MS = 8000;
const ACTIONS = ["pause", "new_section", "undo_section", "private", "stop"];
const SIZES: Record<string, string> = { word: "r0", sticker: "r1", card: "r2", large: "r3" };
const GROUPS: Record<string, string> = { agenda: "Agenda", last: "Last time", tasks: "Your task", prep: "Prepared", store: "From your notes", talk: "From the talk" };

const tiles = el<HTMLDivElement>("tiles");
const outline = el<HTMLElement>("outline");
const strip = el<HTMLDivElement>("strip");
const subtitles = el<HTMLDivElement>("subtitles");
const expanded = new Set<number>();
let outlineSections: Section[] = [];
const alertBar = el<HTMLDivElement>("alert");
let offer: string | null = null;
let alertTimer = 0;
let presetPending = false;
// The tiles of the call: their nodes, their order and the size the talk gives them. While you
// gather a tile the frame decides the sizes; letting go returns to the talk's sizes.
const tileNodes = new Map<string, HTMLElement>();
let order: string[] = [];
const talkSize = new Map<string, string>();
const changedAt = new Map<string, number>();
let gathered: { tile: string; related: string[] } | null = null;
// No tile changes size while the pointer rests on a tile you may be about to click: the layout
// waits until it leaves the tile, or stays still for HOLD_MS. A chip says that tiles wait.
let pointerOver = false;
let layoutWaiting = false;
let holdTimer = 0;
const HOLD_MS = 3000;
const held = el<HTMLDivElement>("held");
// Between a reset and the end of the log the hub replays: the board is laid out once at its
// end, and an old alert does not flash again.
let replaying = false;
const NEW_TILE_MS = 300;
// A tile that came or grew is ringed for a while, so a glance finds what changed.
const FRESH_MS = 4000;
const SIZE_ORDER = ["word", "sticker", "card", "large"];

function markFresh(box: HTMLElement): void {
  box.classList.add("fresh");
  window.clearTimeout(Number(box.dataset.freshTimer));
  box.dataset.freshTimer = String(window.setTimeout(() => box.classList.remove("fresh"), FRESH_MS));
}
const DOUBLE_CLICK_MS = 250;
let clickTimer = 0;
let dividing: string | null = null;
let dismissing: string | null = null;
// One undo for the last dismiss: the tile comes back where it was.
let canUndo = false;
let undoAt: { id: string; index: number } | null = null;
// A gather waits up to ORDER_WAIT_MS for the hub to order the related tiles; sizes never wait.
const ORDER_WAIT_MS = 300;
let orderTimer = 0;

function stopOrderTimer(): void {
  window.clearTimeout(orderTimer);
  orderTimer = 0;
}
const pinned = new Set<string>();
// Tiles that came while one is gathered wait behind a counter, so the frame keeps its place.
let waiting: string[] = [];
let hovered: string | null = null;
// The hub places each tile at the size of a word beside the larger tile closest to it.
let near: Record<string, { above: string[]; below: string[] }> = {};
const wordHost = new Map<string, string>();
// Phrases marked as a question to you: their tile from the talk goes first.
const asked = new Set<number>();
// The agenda the page filled in from the pack, as opposed to one you wrote.
let autoAgenda = "";
// Stop and Private cannot be undone: the first click arms them, a second within CONFIRM_MS acts.
const CONFIRM_MS = 3000;
// A second click sooner than this is the same double click, not a confirmation.
const CONFIRM_AFTER_MS = 400;
const CONFIRM: Record<string, string> = { stop: "End call?", private: "Make private?" };
let armed: { id: string; timer: number; label: string; at: number } | null = null;
let sectionCount = 0;
let soundReady = false;
let titleTimer = 0;
const TITLE_WAIT_MS = 400;
// A preset, kind or profile you chose by hand since you named the call: no remembered preset
// replaces it.
let presetTouched = false;

function warning(m: Message): string {
  const parts: string[] = [];
  const why = String(m.sound_trouble || (m.cpu_ask === true ? "No server answers." : "No server answers, and the laptop does no speech work."));
  if (m.speech === "keep" && m.kept_full === true) parts.push(`${why} Kept sound reached its limit of ${String(m.kept_max_mb)} MB: what is said now is not kept.`);
  else if (m.speech === "keep") parts.push(`${why} The sound is kept, encrypted, and transcribed when a speech service is back.`);
  else if (m.speech === "off") parts.push(`${why} Private call: what is said now is not transcribed or kept.`);
  else if (m.sound_trouble) parts.push(String(m.sound_trouble));
  if (m.cpu_ask === true) parts.push("The laptop's CPU can transcribe with the small model, which transcribes worse.");
  const keptMb = Number(m.kept_mb ?? 0);
  if (keptMb > 0) parts.push(`${keptMb} MB of kept sound waits for its text.`);
  if (m.kept_notice) parts.push(String(m.kept_notice));
  const ended = Number(m.waiting ?? 0);
  if (ended) parts.push(`${ended} ended call${ended > 1 ? "s wait" : " waits"} for a speech service: the files are written once the kept sound has its text.`);
  // The hub decides it: NO_SPEECH_S in hub.py. Late text shows in the header, which turns red:
  // a bar that comes and goes with it would push the tiles down and back.
  if (m.no_speech === true) {
    parts.push("No speech heard for 20 s. Is the right microphone and output chosen in [speech]?");
  }
  if (m.sound !== true) parts.push("No speech service is set: add a [speech] section to the config.");
  return parts.join(" ");
}

// Kept sound that was waiting and is now gone: its text is written and the sound deleted.
let keptBefore = 0;

function showState(m: Message): void {
  const keptNow = Number(m.kept_mb ?? 0);
  if (keptBefore > 0 && keptNow === 0) showAlert("Kept sound", "transcribed and deleted", true);
  keptBefore = keptNow;
  const listening = m.listening === true;
  const paused = m.paused === true;
  // After Stop the microphone is off, and the call stays on screen until its files are written.
  const stopping = m.stopping === true;
  setInMeeting(listening || paused || stopping);
  el("dot").className = listening ? "on" : paused ? "paused" : "";
  const option = m.speech === "keep" || m.speech === "off" || stopping ? "" : String(m.speech ?? "");
  const state = stopping ? "Not listening · writing the summary…" : listening ? "Listening" : paused ? "Paused" : "Not listening";
  // LATE_MS in hub.py.
  const late = m.late === true ? " · text over 5 s late" : "";
  el("status").textContent = (inMeeting && option ? `${state} · ${option}` : state) + late;
  const packs = (m.packs ?? {}) as Record<string, string>;
  const type = m.kind === "interview" ? ` · ${packs[String(m.pack)] ?? String(m.pack)}` : "";
  el("meta").textContent = inMeeting ? `${String(m.title ?? "")} · ${String(m.profile ?? "")}${type}` : "";
  fillPacks(el<HTMLSelectElement>("pack"), packs, String(m.default_pack ?? ""));
  const callPack = el<HTMLSelectElement>("callpack");
  fillPacks(callPack, packs, String(m.pack ?? ""));
  callPack.value = String(m.pack ?? "");
  callPack.hidden = !inMeeting || m.kind !== "interview";
  for (const id of ACTIONS) {
    el(id).hidden = !inMeeting;
    el<HTMLButtonElement>(id).disabled = stopping;
  }
  showCodeButtons();
  showUndoSection();
  el("debug_open").hidden = !inMeeting;
  el("compact_open").hidden = !inMeeting;
  if (!inMeeting && document.body.classList.contains("compact")) toggleCompact();
  if (!inMeeting) closeDebug();
  el("private").hidden = !inMeeting || m.profile === "private";
  showUndo();
  el("pause").textContent = paused ? "Resume" : "Pause";
  soundReady = m.sound === true;
  const startButton = el<HTMLButtonElement>("start");
  startButton.disabled = !soundReady;
  // The warning above says why; the form stays, so you can prepare the call meanwhile.
  el("offer-note").textContent = soundReady ? "" : "Start needs a speech service: add a [speech] section to the config (sufler init writes a sample).";
  el("warn-text").textContent = warning(m);
  el("cpu_buttons").hidden = m.cpu_ask !== true;
  el("warn").hidden = !el("warn-text").textContent;
  document.querySelector("header")?.classList.toggle("late", m.late === true);
  if (inMeeting) offer = null;
  else if (offer === null && !el("done").classList.contains("show")) openForm();
  showOffer();
}

// The form for the next call; its brief shows the tiles you would start with.
function openForm(): void {
  offer = titleValue();
  showOffer();
  askBrief();
  if (document.activeElement === document.body) el("title").focus();
}

// An agenda the brief filled in, which your own typing replaces.
function setAgenda(text: string): void {
  el<HTMLTextAreaElement>("agenda").value = autoAgenda = text;
  sizeAgenda();
}

function sizeAgenda(): void {
  const agenda = el<HTMLTextAreaElement>("agenda");
  agenda.rows = Math.min(12, Math.max(3, agenda.value.split("\n").length + 1));
}

// The interview types; a choice you made stays while the list is refreshed.
function fillPacks(select: HTMLSelectElement, packs: Record<string, string>, fallback: string): void {
  const chosen = select.value || fallback;
  select.replaceChildren(
    ...Object.entries(packs).map(([value, title]) => {
      const option = node("option", "", title) as HTMLOptionElement;
      option.value = value;
      return option;
    }),
  );
  if (chosen in packs) select.value = chosen;
}

function preset(): { kind: string; pack: string; profile: string } {
  return {
    kind: el<HTMLSelectElement>("kind").value,
    pack: el<HTMLSelectElement>("pack").value,
    profile: el<HTMLSelectElement>("profile").value,
  };
}

function showOffer(): void {
  el("offer").classList.toggle("show", offer !== null);
}

function askBrief(): void {
  el("offer").classList.toggle("interview", el<HTMLSelectElement>("kind").value === "interview");
  if (offer !== null) send({ type: "brief", title: offer, ...preset() });
}

function tileNode(t: Tile): HTMLElement {
  const box = node("div", `tile g-${t.group} ${sizeClass(t.size)}`);
  box.dataset.tile = t.id;
  box.append(node("div", "kind", GROUPS[t.group] ?? t.group), node("div", "title", t.title));
  if (t.line) box.append(node("div", "line", t.line));
  if (t.points.length) {
    const list = node("ul", "");
    for (const point of t.points) list.append(node("li", "", point));
    box.append(list);
  }
  if (t.source) box.append(node("div", "src", t.source));
  return box;
}

function sizeClass(size: string): string {
  return SIZES[size] ?? "r1";
}

function sized(id: string, size: string): HTMLElement | undefined {
  const box = tileNodes.get(id);
  if (!box) return undefined;
  const cls = sizeClass(size);
  if (!box.classList.contains(cls)) {
    box.classList.remove(...Object.values(SIZES));
    box.classList.add(cls);
    changedAt.set(id, performance.now());
  }
  return box;
}

function showCount(): void {
  const count = frameLabel.querySelector<HTMLElement>(".count");
  if (count) count.textContent = waiting.length ? `${waiting.length} new` : "";
}

// win-09: the compact strip under the camera shows the state and the largest tile only: the
// gathered one, or else the first of the largest size.
function showCompact(): void {
  const box = el("compact-tile");
  const rank = (id: string) => SIZE_ORDER.indexOf(talkSize.get(id) ?? "");
  const top = gathered?.tile ?? order.reduce<string | null>((best, id) => (best === null || rank(id) > rank(best) ? id : best), null);
  const tile = top ? tileNodes.get(top) : undefined;
  if (!tile) {
    box.replaceChildren(node("span", "none", "No tile yet"));
    return;
  }
  const part = (cls: string) => tile.querySelector(`:scope > .${cls}`)?.textContent ?? "";
  box.replaceChildren(node("span", "title", part("title")));
  if (part("line")) box.append(node("span", "line", part("line")));
  for (const point of tile.querySelectorAll(":scope > ul > li")) box.append(node("span", "point", point.textContent ?? ""));
}

function toggleCompact(): void {
  const on = document.body.classList.toggle("compact");
  el("compact_open").classList.toggle("on", on);
  if (on) showCompact();
}

function layout(force = false): void {
  if (replaying) return;
  if (document.body.classList.contains("compact")) showCompact();
  if (pointerOver && !force) {
    layoutWaiting = true;
    held.hidden = false;
    return;
  }
  layoutWaiting = false;
  held.hidden = true;
  if (!gathered || orderTimer) {
    place(tiles, order.flatMap(withWords));
    showColumns();
    return;
  }
  const g = gathered;
  const inFrame = [g.tile, ...g.related].flatMap((id) => sized(id, id === g.tile ? "large" : "card") ?? []);
  place(frame, [frameLabel, ...inFrame]);
  const rest = order.filter((id) => id !== g.tile && !g.related.includes(id) && !waiting.includes(id));
  if (inCodingView()) {
    // The tile column keeps the talk's sizes; the gathered tile opens in the details columns.
    place(tiles, rest.flatMap(withWords));
    showColumns();
  } else {
    const restSize = (id: string) => (pinned.has(id) ? talkSize.get(id) ?? "sticker" : "sticker");
    place(tiles, [frame, ...rest.flatMap((id) => sized(id, restSize(id)) ?? [])]);
  }
  showCount();
}

// win-19: in the coding view a gathered tile opens in the details columns, the way columns open
// in a file manager. A click on a related tile there opens the next column; a second click or
// Esc closes the last one. The last column holds the tiles themselves, the earlier ones copies.
// When the columns would take the code's half of the window, the leftmost close.
const columns = el<HTMLElement>("columns");
let columnChain: { tile: string; related: string[] }[] = [];
const COLUMN_PX = 360;

function showColumns(): void {
  const open = inCodingView() && gathered !== null && !orderTimer;
  document.querySelector("main")?.classList.toggle("columns", open);
  if (!open) {
    columns.replaceChildren();
    return;
  }
  const room = Math.max(1, Math.floor((window.innerWidth / 2 - 340) / COLUMN_PX));
  const past = room > 1 ? columnChain.slice(0, -1).slice(-(room - 1)) : [];
  const copies = past.map((c) => {
    const column = node("div", "box past");
    for (const id of [c.tile, ...c.related]) {
      const copy = tileNodes.get(id)?.cloneNode(true) as HTMLElement | undefined;
      if (!copy) continue;
      copy.classList.remove(...Object.values(SIZES), "fresh");
      copy.classList.add(id === c.tile ? "r3" : "r1");
      copy.tabIndex = -1;
      copy.querySelector(".acts")?.remove();
      column.append(copy);
    }
    return column;
  });
  columns.replaceChildren(...copies, frame);
}

function chainFocus(m: Message): void {
  if (!inCodingView() || typeof m.tile !== "string") {
    columnChain = [];
    return;
  }
  const tile = m.tile;
  const related = (m.related as string[]) ?? [];
  const at = columnChain.findIndex((c) => c.tile === tile);
  if (at >= 0) columnChain = columnChain.slice(0, at);
  else if (!columnChain.at(-1)?.related.includes(tile)) columnChain = [];
  columnChain.push({ tile, related });
}

// A second click on the open tile, or Esc, goes back one column; with one left it lets go.
function backOneColumn(): void {
  const back = inCodingView() && columnChain.length > 1 ? columnChain[columnChain.length - 2].tile : null;
  send({ type: "focus", tile: back });
}

// Moving the same tiles back into place would still drop a selection or focus inside them.
function place(into: HTMLElement, boxes: HTMLElement[]): void {
  const now = into.children;
  if (boxes.length !== now.length || boxes.some((b, i) => b !== now[i])) into.replaceChildren(...boxes);
}

// The frame of the gathered tiles is one node, so laying out again keeps what is inside it.
const frame = node("div", "box");
const frameLabel = node("div", "label", "Gathered");
frameLabel.append(node("span", "count"));

function isWord(id: string): boolean {
  return talkSize.get(id) === "word";
}

// The same wrappers each time, or laying out would put the whole board in again.
const nearNodes = new Map<string, { group: HTMLElement; above: HTMLElement; below: HTMLElement }>();

function withWords(id: string): HTMLElement[] {
  const host = Object.keys(near).find((h) => [...near[h].above, ...near[h].below].includes(id));
  if (isWord(id) && host && !isWord(host)) return [];
  const box = sized(id, talkSize.get(id) ?? "sticker");
  if (!box) return [];
  if (wordHost.delete(id)) changedAt.set(id, performance.now());
  const beside = near[id];
  if (!beside || isWord(id)) return [box];
  const words = (ids: string[]) =>
    ids.filter(isWord).flatMap((w) => {
      const word = sized(w, "word");
      if (!word) return [];
      // A word that moved to another tile may have moved under the pointer.
      if (wordHost.get(w) !== id) changedAt.set(w, performance.now());
      wordHost.set(w, id);
      return [word];
    });
  let g = nearNodes.get(id);
  if (!g) {
    g = { group: node("div", "near"), above: node("div", "words"), below: node("div", "words") };
    nearNodes.set(id, g);
  }
  place(g.above, words(beside.above));
  place(g.below, words(beside.below));
  place(g.group, [g.above, box, g.below]);
  return [g.group];
}

function liveTile(t: Tile): HTMLElement {
  const box = tileNode(t);
  // Tab reaches the board once; the arrows move between its tiles.
  box.tabIndex = tileNodes.size ? -1 : 0;
  const acts = node("div", "acts");
  const pin = node("button", "", "Pin");
  pin.dataset.act = "pin";
  pin.title = "Pin: keep this size (P)";
  const dismiss = node("button", "", "×");
  dismiss.dataset.act = "dismiss";
  dismiss.title = "Dismiss: a wrong tile (Delete)";
  acts.append(pin, dismiss);
  box.prepend(acts);
  return box;
}

function showTile(m: Message): void {
  const id = String(m.id);
  if (m.op === "add") {
    const box = liveTile(m as unknown as Tile);
    tileNodes.set(id, box);
    if (gathered && dividing === null) waiting.push(id);
    changedAt.set(id, performance.now());
    const after = typeof m.after === "string" ? order.indexOf(m.after) : -1;
    // A part of a divided tile takes the place of the tile it came from.
    if (after >= 0) order.splice(after + 1, 0, id);
    else if (m.why === "undo" && undoAt?.id === id) order.splice(undoAt.index, 0, id);
    else if (typeof m.phrase === "number" && asked.has(m.phrase)) {
      order.unshift(id);
      tiles.scrollTop = 0;
    } else order.push(id);
  } else if (m.op === "remove") {
    if (dismissing === id) undoAt = { id, index: order.indexOf(id) };
    const gone = tileNodes.get(id);
    tileNodes.delete(id);
    if (gone?.tabIndex === 0) {
      const next = tileNodes.get(order[order.indexOf(id) + 1] ?? order[order.indexOf(id) - 1] ?? "");
      if (next) next.tabIndex = 0;
      if (gone.contains(document.activeElement)) next?.focus();
    }
    nearNodes.delete(id);
    order = order.filter((o) => o !== id);
    waiting = waiting.filter((o) => o !== id);
    pinned.delete(id);
  }
  let reveal: HTMLElement | null = null;
  if (m.op !== "remove") {
    const before = SIZE_ORDER.indexOf(talkSize.get(id) ?? "");
    const box = tileNodes.get(id);
    if (box && !replaying && SIZE_ORDER.indexOf(String(m.size)) > before) {
      markFresh(box);
      if (m.size === "large") reveal = box;
    }
    talkSize.set(id, String(m.size));
  }
  // The parts of a tile you divided show at once; the tile goes last, after its parts came.
  // A tile you dismissed goes at once too.
  const yours = m.op === "remove" && (dividing === id || dismissing === id);
  if (m.op === "add" && waiting.includes(id)) showCount();
  else layout(yours);
  if (yours) dividing = dismissing = null;
  // The subject of the talk now may have grown below the fold; a selection keeps its place.
  const selecting = !(getSelection()?.isCollapsed ?? true);
  if (reveal?.isConnected && !layoutWaiting && !selecting) reveal.scrollIntoView({ block: "nearest" });
}

// The details grow in place inside the tile: nothing else in the frame moves.
// The card's line in the language the others speak, to say aloud, above your own line.
function showCardLine(m: Message): void {
  const box = tileNodes.get(String(m.tile));
  const line = box?.querySelector(".line");
  if (!box || !line) return;
  box.querySelector(".say")?.remove();
  const say = node("div", "say", String(m.text));
  say.lang = String(m.lang);
  say.title = "To say aloud";
  line.before(say);
}

// Mermaid comes from the hub, copied from the project's own build, and loads with the first
// diagram. Strict mode: no HTML labels, no links and no click handlers in model-written source.
interface MermaidApi {
  initialize(config: Record<string, unknown>): void;
  parse(source: string): Promise<unknown>;
  render(id: string, source: string): Promise<{ svg: string }>;
}
let mermaidReady: Promise<MermaidApi> | null = null;
let diagramCount = 0;

function loadMermaid(): Promise<MermaidApi> {
  mermaidReady ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "/mermaid.js";
    script.onload = () => {
      const api = (window as unknown as { mermaid: MermaidApi }).mermaid;
      api.initialize({ startOnLoad: false, securityLevel: "strict", theme: "dark", htmlLabels: false,
        flowchart: { htmlLabels: false } });
      resolve(api);
    };
    script.onerror = () => reject(new Error("mermaid.js did not load"));
    document.head.append(script);
  });
  return mermaidReady;
}

// A diagram that does not parse leaves the text alone; the hub logs it, with no retry.
function drawDiagram(tile: string, part: HTMLElement, source: string): void {
  const box = node("div", "diagram");
  part.append(box);
  loadMermaid()
    .then(async (api) => {
      await api.parse(source);
      const { svg } = await api.render(`diagram-${++diagramCount}`, source);
      const picture = new DOMParser().parseFromString(svg, "image/svg+xml").documentElement;
      box.replaceChildren(document.importNode(picture, true));
    })
    .catch((error: unknown) => {
      box.remove();
      send({ type: "diagram_failed", tile, error: String(error).slice(0, 300) });
    });
}

function showDetails(m: Message): void {
  const box = tileNodes.get(String(m.tile));
  if (!box) return;
  const d = m as unknown as Details;
  const part = node("div", "details");
  part.append(node("p", "explain", d.explain));
  if (d.example) part.append(node("p", "example", d.example));
  for (const s of d.sources) part.append(node("div", "src", s.path));
  for (const old of box.querySelectorAll(".details")) old.remove();
  box.append(part);
  if (d.diagram) drawDiagram(String(m.tile), part, d.diagram);
}

// The explanation shows as it is written; the finished details take its place.
function streamDetails(m: Message): void {
  const box = tileNodes.get(String(m.tile));
  if (!box) return;
  if (m.clear === true) {
    box.querySelector(".details.streaming")?.remove();
    // Gathered again, the tile gets a new call: written details stay once they came.
    if (!box.querySelector(".details")) {
      box.append(node("div", "details failed", "No model wrote the details: gather the tile again to try once more."));
    }
    return;
  }
  writingPart(box).querySelector(".explain")?.append(String(m.more));
}

// Until the first words come, an empty explanation reads "Writing details…".
function writingPart(box: HTMLElement): HTMLElement {
  let part = box.querySelector<HTMLElement>(".details.streaming");
  if (!part) {
    box.querySelector(".details.failed")?.remove();
    part = node("div", "details streaming");
    part.append(node("p", "explain", ""));
    box.append(part);
  }
  return part;
}

function showPin(m: Message): void {
  const id = String(m.tile);
  if (m.on === true) pinned.add(id);
  else pinned.delete(id);
  tileNodes.get(id)?.classList.toggle("pinned", m.on === true);
}

function showFocus(m: Message): void {
  gathered = typeof m.tile === "string" ? { tile: m.tile, related: m.related as string[] } : null;
  chainFocus(m);
  if (!gathered) waiting = [];
  stopOrderTimer();
  if (gathered && gathered.related.length > 1) orderTimer = window.setTimeout(orderCame, ORDER_WAIT_MS);
  // The hub writes the details of a tile once; until they come the tile says it waits.
  const box = gathered ? tileNodes.get(gathered.tile) : undefined;
  if (box && !replaying && !box.querySelector(".details:not(.failed)")) writingPart(box);
  layout(true); // your own click never waits for the pointer to leave
}

// The frame shows once, in the order that came in time: nothing moves under your eyes later.
function orderCame(m?: Message): void {
  if (m && (!orderTimer || gathered?.tile !== m.tile)) return;
  if (m && gathered && Array.isArray(m.related)) {
    gathered.related = m.related as string[];
    const last = columnChain.at(-1);
    if (last?.tile === gathered.tile) last.related = gathered.related;
  }
  stopOrderTimer();
  layout(true);
}

function setCanUndo(can: boolean): void {
  canUndo = can;
  showUndo();
}

function showUndo(): void {
  el("undo_dismiss").hidden = !inMeeting;
  el("undo_dismiss").classList.toggle("away", !canUndo);
}

// The arrows move the focus to the nearest tile on that side, as the tiles are placed now.
function moveFocus(from: HTMLElement, key: string): void {
  const all = [...tiles.querySelectorAll<HTMLElement>(".tile")];
  const a = from.getBoundingClientRect();
  const [ax, ay] = [a.left + a.width / 2, a.top + a.height / 2];
  let best: HTMLElement | null = null;
  let bestScore = Infinity;
  for (const tile of all) {
    if (tile === from) continue;
    const b = tile.getBoundingClientRect();
    const [dx, dy] = [b.left + b.width / 2 - ax, b.top + b.height / 2 - ay];
    const ahead = { ArrowRight: dx, ArrowLeft: -dx, ArrowDown: dy, ArrowUp: -dy }[key] ?? 0;
    if (ahead <= 1) continue;
    const across = key === "ArrowLeft" || key === "ArrowRight" ? Math.abs(dy) : Math.abs(dx);
    const score = ahead + 2 * across;
    if (score < bestScore) [best, bestScore] = [tile, score];
  }
  if (!best) return;
  from.tabIndex = -1;
  best.tabIndex = 0;
  best.focus();
  best.scrollIntoView({ block: "nearest" });
}

function focusedTile(): string | null {
  const active = document.activeElement;
  return active instanceof HTMLElement && active.matches("#tiles .tile") ? active.dataset.tile ?? null : null;
}

function tileAt(event: Event): string | null {
  return (event.target as HTMLElement).closest<HTMLElement>(".tile")?.dataset.tile ?? null;
}

function clickedTile(event: MouseEvent): string | null {
  const id = tileAt(event);
  if (!id || !inMeeting) return null;
  // A tile that just appeared or changed size may have moved under the pointer.
  return performance.now() - (changedAt.get(id) ?? 0) < NEW_TILE_MS ? null : id;
}

// The preset last used with this title is offered once, when you name the call; it is applied
// only when you start (win-11).
function offerPreset(last: Record<string, string> | null): boolean {
  if (!presetPending) return false;
  presetPending = false;
  let changed = false;
  for (const id of ["kind", "pack", "profile"]) {
    const select = el<HTMLSelectElement>(id);
    const value = last?.[id];
    if (value && value !== select.value && [...select.options].some((o) => o.value === value)) {
      select.value = value;
      changed = true;
    }
  }
  if (changed) askBrief();
  return changed;
}

function showBrief(m: Message): void {
  if (inMeeting) return; // during the call the tiles come from the log
  if (offerPreset(m.preset as Record<string, string> | null)) return; // a new brief follows
  const list = m.tiles as Tile[];
  tiles.replaceChildren(...list.map(tileNode));
  // The agenda of the pack opens its sections, unless you wrote your own.
  const agenda = el<HTMLTextAreaElement>("agenda");
  if (offer !== null && (!agenda.value.trim() || agenda.value === autoAgenda)) {
    setAgenda(list.filter((t) => t.group === "agenda").map((t) => t.title).join("\n"));
  }
}

// Your name said in the talk flashes red; a notice of the hub shows in amber and stays still.
function showAlert(label: string, text: string, info = false): void {
  alertBar.replaceChildren(node("span", "label", label), document.createTextNode(text));
  alertBar.classList.toggle("info", info);
  alertBar.style.top = underHeader(); // over the tiles, which keep their place
  alertBar.classList.remove("show");
  void alertBar.offsetWidth; // restarts the flash when alerts follow each other
  alertBar.classList.add("show");
  window.clearTimeout(alertTimer);
  alertTimer = window.setTimeout(() => alertBar.classList.remove("show"), ALERT_MS);
}

// The left column is the history: top-level sections the talk has left, each with its compact
// lines; a click shows its subsections. The open section and its subsections are a strip of
// titles above the tiles, followed by the agenda items nobody has talked about yet.
function showOutline(sections: Section[]): void {
  sectionCount = sections.length;
  showUndoSection();
  const tops: { top: Section; subs: Section[] }[] = [];
  for (const s of sections) {
    if (s.level === 1 || !tops.length) tops.push({ top: s, subs: [] });
    else tops[tops.length - 1].subs.push(s);
  }
  const current = tops.find((g) => g.top.open || g.subs.some((s) => s.open));
  const history = tops
    // A section that lost all its phrases to the next one, as "Opening" often does, is no history.
    .filter((g) => g !== current && !g.top.grey && [g.top, ...g.subs].some((s) => s.phrases > 0))
    .sort((a, b) => a.top.t.localeCompare(b.top.t));
  outlineSections = sections;
  const known = new Set([...outline.children].map((c) => (c as HTMLElement).dataset.part));
  // The outline comes after every phrase: only changed rows are rebuilt, so you can stay
  // scrolled up and a selection in a row survives.
  patch(outline, history.map((g) => {
    const open = g.subs.length > 0 && expanded.has(g.top.id);
    const sig = JSON.stringify([g.top.title, g.top.lines, g.subs.length, open && g.subs.map((s) => [s.title, s.level, s.lines])]);
    return { key: String(g.top.id), sig, make: () => {
      const row = node("div", "section");
      row.append(node("div", "title", g.top.title));
      for (const line of g.top.lines) row.append(node("div", "lines", line));
      if (open) {
        for (const s of g.subs) {
          const sub = node("div", "sub", s.title);
          sub.style.paddingLeft = `${(s.level - 1) * 14}px`;
          row.append(sub);
          for (const line of s.lines) row.append(node("div", "lines", line));
        }
      }
      if (g.subs.length) {
        row.classList.add("more");
        row.addEventListener("click", () => {
          if (!expanded.delete(g.top.id)) expanded.add(g.top.id);
          showOutline(outlineSections);
        });
      }
      return row;
    } };
  }));
  if (history.some((g) => !known.has(String(g.top.id)))) outline.scrollTop = outline.scrollHeight;
  const parts: HTMLElement[] = [];
  if (current) {
    for (const s of [current.top, ...current.subs]) {
      if (parts.length) parts.push(node("span", "sep", s.level > 1 ? "›" : "·"));
      parts.push(node("span", s.open ? "open" : "", s.title));
    }
  }
  for (const g of tops.filter((g) => g !== current && g.top.grey)) parts.push(node("span", "later", g.top.title));
  strip.replaceChildren(...parts);
}

// The subtitle strip: the last two translated phrases of others. A late one never shows.
function showTranslation(m: Message): void {
  if (m.late || !m.text) return;
  const line = node("div", "line");
  line.append(node("span", "who", String(m.name ?? "")), node("span", "", String(m.text)));
  subtitles.append(line);
  while (subtitles.childElementCount > 2) subtitles.firstElementChild?.remove();
}

function receive(m: Message): void {
  switch (m.type) {
    case "state": showState(m); break;
    case "reset":
      replaying = true;
      clearLive();
      expanded.clear();
      tileNodes.clear();
      order = [];
      talkSize.clear();
      gathered = null;
      columnChain = [];
      stopOrderTimer();
      canUndo = false;
      undoAt = null;
      pinned.clear();
      waiting = [];
      near = {};
      wordHost.clear();
      nearNodes.clear();
      asked.clear();
      sectionCount = 0;
      resetCoding();
      resetDebug();
      resetDone();
      // A hub that came back cleared the brief of an open form: ask for it again.
      askBrief();
      break;
    case "brief": showBrief(m); break;
    case "tile": showTile(m); break;
    case "focus": showFocus(m); break;
    case "order": orderCame(m); break;
    case "translation": showTranslation(m); break;
    case "details": showDetails(m); break;
    case "card_line": showCardLine(m); break;
    case "details_text": streamDetails(m); break;
    case "divide": dividing = String(m.tile); break;
    case "pin": showPin(m); break;
    case "words_view":
      // It comes after every tile and signal event: an unchanged one would only rebuild the board.
      if (JSON.stringify(m.near) !== JSON.stringify(near)) {
        near = m.near as typeof near;
        layout();
      }
      break;
    case "dismiss":
      dismissing = String(m.tile);
      setCanUndo(true);
      break;
    case "action":
      if (m.name === "undo_dismiss") setCanUndo(false);
      break;
    case "voice": showVoice(m); break;
    case "rated": showRated(m); break;
    case "replayed":
      replaying = false;
      layout();
      break;
    case "alert": if (!replaying) showAlert("Said your name", String(m.text)); break;
    case "store_off": if (!replaying) showAlert("No tiles from the knowledge base:", String(m.reason), true); break;
    case "task_unread": if (!replaying) showAlert("Screenshot not read:", "no vision model could read it. Try again, or copy the text.", true); break;
    case "mark":
      if (m.mark === "question_to_me") asked.add(Number(m.phrase));
      break;
    case "outline_view": showOutline(m.sections as Section[]); break;
    case "coding": showCoding(m); break;
    case "coding_text": streamCoding(m); break;
    case "done":
      showDone(m);
      offer = null;
      showOffer();
      clearLive();
      break;
    case "debug": showDebug(m); break;
    case "report": el("report-path").textContent = `Wrote ${String(m.path)}`; break;
  }
}

// Without the hub a click would be lost: the page dims and its buttons wait for it.
function setOffline(off: boolean): void {
  document.body.classList.toggle("offline", off);
  for (const b of document.querySelectorAll<HTMLButtonElement | HTMLSelectElement>("header button, header select")) {
    if (b.id !== "help_open") b.disabled = off;
  }
  if (off) {
    el("status").textContent = "Hub not reachable · reconnecting";
    el("dot").className = "";
  }
}

function connect(): void {
  const socket = new WebSocket(`ws://${location.host}`);
  setSocket(socket);
  socket.onopen = () => {
    setOffline(false);
    send({ hello: "page" });
  };
  socket.onmessage = (event) => receive(JSON.parse(String(event.data)) as Message);
  socket.onclose = () => {
    setOffline(true);
    window.setTimeout(connect, 1000);
  };
}

function clearLive(): void {
  for (const area of [tiles, outline, strip, subtitles]) area.replaceChildren();
}

function showUndoSection(): void {
  el("undo_section").hidden = !inMeeting;
  el("undo_section").classList.toggle("away", sectionCount < 2);
}

function titleValue(): string {
  return el<HTMLInputElement>("title").value.trim();
}

function toggleHelp(): void {
  const help = el("help");
  help.hidden = !help.hidden;
  if (!help.hidden) help.style.top = underHeader();
}

function undoDismiss(): void {
  send({ type: "action", name: "undo_dismiss" });
}

function start(): void {
  if (offer === null || !soundReady) return;
  // Enter pressed before the title's last preset could be offered: the hub applies it.
  const remembered = titleTimer !== 0 && !presetTouched;
  window.clearTimeout(titleTimer);
  titleTimer = 0;
  offer = titleValue();
  send({ type: "start", title: offer, agenda: el<HTMLTextAreaElement>("agenda").value, ...preset(), remembered });
}

function disarm(): void {
  if (!armed) return;
  window.clearTimeout(armed.timer);
  const button = el(armed.id);
  button.classList.remove("confirm");
  button.textContent = armed.label;
  armed = null;
}

for (const id of ACTIONS) {
  el(id).addEventListener("click", () => {
    if (id in CONFIRM && armed?.id !== id) {
      disarm();
      const button = el(id);
      const label = button.textContent ?? "";
      button.classList.add("confirm");
      button.textContent = CONFIRM[id];
      armed = { id, timer: window.setTimeout(disarm, CONFIRM_MS), label, at: performance.now() };
      return;
    }
    if (armed && performance.now() - armed.at < CONFIRM_AFTER_MS) return;
    disarm();
    send({ type: "action", name: id });
  });
}

el("help_open").addEventListener("click", toggleHelp);
el("compact_open").addEventListener("click", toggleCompact);
for (const id of ["confirm_cpu", "dismiss_cpu", "always_hq"]) el(id).addEventListener("click", () => send({ type: id }));
el("undo_dismiss").addEventListener("click", undoDismiss);
el("start").addEventListener("click", start);
el("debug_open").addEventListener("pointerdown", (event) => event.preventDefault()); // keeps the focus where it was
el("debug_open").addEventListener("click", toggleDebug);
// A title you used before brings its last preset once you stop typing (win-11); an untitled
// call is named from its talk after it ends.
el("title").addEventListener("input", () => {
  window.clearTimeout(titleTimer);
  presetTouched = false;
  titleTimer = window.setTimeout(() => {
    titleTimer = 0;
    if (inMeeting || offer === null) return; // the call started, or ended, meanwhile
    presetPending = true;
    openForm();
  }, TITLE_WAIT_MS);
});
el("agenda").addEventListener("input", sizeAgenda);
el("new_call").addEventListener("click", () => {
  el("done").classList.remove("show");
  el<HTMLInputElement>("title").value = "";
  // A new call starts from its own pack's agenda, not from the last call's.
  setAgenda("");
  openForm();
  el("title").focus();
});
for (const id of ["profile", "kind", "pack"]) {
  el(id).addEventListener("change", () => {
    presetTouched = true;
    askBrief();
  });
}
el("callpack").addEventListener("change", () => send({ type: "pack", pack: el<HTMLSelectElement>("callpack").value }));
function release(): void {
  window.clearTimeout(holdTimer);
  pointerOver = false;
  if (layoutWaiting) layout();
}

tiles.addEventListener("pointerover", (event) => {
  hovered = tileAt(event);
  if (hovered) pointedAt(hovered);
});
tiles.addEventListener("pointermove", (event) => {
  if (!tileAt(event)) {
    release();
    return;
  }
  pointerOver = true;
  window.clearTimeout(holdTimer);
  holdTimer = window.setTimeout(release, HOLD_MS);
});
tiles.addEventListener("pointerleave", () => {
  hovered = null;
  release();
});
function tileClick(event: MouseEvent): void {
  const id = clickedTile(event);
  if (!id) return;
  const act = (event.target as HTMLElement).closest<HTMLElement>("button[data-act]")?.dataset.act;
  if (act) {
    send({ type: act, tile: id });
    return;
  }
  window.clearTimeout(clickTimer);
  // A double click divides; the first click of it must not gather.
  clickTimer = window.setTimeout(() => {
    if (gathered?.tile === id) backOneColumn();
    else send({ type: "focus", tile: id });
  }, DOUBLE_CLICK_MS);
}

tiles.addEventListener("click", tileClick);
columns.addEventListener("click", tileClick);
tiles.addEventListener("dblclick", (event) => {
  window.clearTimeout(clickTimer);
  const id = clickedTile(event);
  if (id) send({ type: "divide", tile: id });
});
document.addEventListener("keydown", (event) => {
  const typing = event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLInputElement;
  // Enter in the title field starts too; in the agenda it is a new line.
  // A focused button takes Enter as its own click.
  const own = event.target instanceof HTMLTextAreaElement || event.target instanceof HTMLButtonElement;
  if (event.key === "Enter" && offer !== null && !own) start();
  if (event.key === "Escape") {
    if (gathered) backOneColumn();
    el("help").hidden = true;
  }
  if (event.key === "`" && inMeeting && !typing) toggleDebug();
  if ((event.key === "k" || event.key === "K") && inMeeting && !typing && !event.ctrlKey && !event.metaKey && !event.altKey) toggleCompact();
  if (event.key === "?" && !typing) toggleHelp();
  if (canUndo && inMeeting && !typing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    undoDismiss();
  }
  // Plain letters only: Ctrl+W would close the browser tab.
  const plain = !typing && !event.ctrlKey && !event.metaKey && !event.altKey;
  if (plain) codingKey(event.key.toLowerCase());
  // P and Delete act on the tile under the pointer, or else on the one with the focus.
  const target = hovered ?? focusedTile();
  if (target && inMeeting && plain && tileNodes.has(target)) {
    if (event.key === "p" || event.key === "P") send({ type: "pin", tile: target });
    if (event.key === "Delete") send({ type: "dismiss", tile: target });
  }
  const focused = focusedTile();
  if (focused && inMeeting && plain) {
    if (event.key.startsWith("Arrow")) {
      event.preventDefault();
      moveFocus(tileNodes.get(focused) as HTMLElement, event.key);
    }
    if (event.key === "Enter") {
      if (gathered?.tile === focused) backOneColumn();
      else send({ type: "focus", tile: focused });
    }
  }
});
onViewChange(() => {
  if (gathered) send({ type: "focus", tile: null }); // a gather belongs to the view it began in
  layout(true);
});
connect();
