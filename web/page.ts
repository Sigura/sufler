// The bare page: a view of the hub's event log. Meeting text is untrusted, so it only ever
// reaches the screen through textContent. During the call it shows no phrase of the talk
// (win-17): the transcript appears only in the view after the meeting.

import { closeDebug, pointedAt, resetDebug, showDebug, toggleDebug } from "./debug.js";
import { codingKey, resetCoding, showCodeButtons, showCoding, streamCoding } from "./coding.js";
import { el, inMeeting, node, patch, place, send, setInMeeting, setSocket, underHeader } from "./common.js";
import type { Message } from "./common.js";

interface Section { id: number; title: string; level: number; open: boolean; grey: boolean; t: string; phrases: number; lines: string[] }
interface Tile { id: string; group: string; size: string; title: string; line: string; points: string[]; source: string }
interface Said { id: number; t: string; speaker: string; name: string; voice: string | null; text: string }
interface Talk { title: string; level: number; phrases: Said[] }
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
const talk = el<HTMLDivElement>("talk");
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
// No tile changes size while the pointer is over the tiles: the layout waits until it leaves.
let pointerOver = false;
let layoutWaiting = false;
const NEW_TILE_MS = 300;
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
const CONFIRM: Record<string, string> = { stop: "End call?", private: "Make private?" };
let armed: { id: string; timer: number; label: string } | null = null;
let sectionCount = 0;
let soundReady = false;
let titleTimer = 0;
const TITLE_WAIT_MS = 400;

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
  if (m.late === true) parts.push("The text comes more than 5 s after the talk.");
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
  setInMeeting(listening || paused);
  el("dot").className = listening ? "on" : paused ? "paused" : "";
  const option = m.speech === "keep" || m.speech === "off" ? "" : String(m.speech ?? "");
  const state = listening ? "Listening" : paused ? "Paused" : "Not listening";
  el("status").textContent = inMeeting && option ? `${state} · ${option}` : state;
  const packs = (m.packs ?? {}) as Record<string, string>;
  const type = m.kind === "interview" ? ` · ${packs[String(m.pack)] ?? String(m.pack)}` : "";
  el("meta").textContent = inMeeting ? `${String(m.title ?? "")} · ${String(m.profile ?? "")}${type}` : "";
  fillPacks(el<HTMLSelectElement>("pack"), packs, String(m.default_pack ?? ""));
  const callPack = el<HTMLSelectElement>("callpack");
  fillPacks(callPack, packs, String(m.pack ?? ""));
  callPack.value = String(m.pack ?? "");
  callPack.hidden = !inMeeting || m.kind !== "interview";
  for (const id of ACTIONS) el(id).hidden = !inMeeting;
  showCodeButtons();
  showUndoSection();
  el("debug_open").hidden = !inMeeting;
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
  const count = tiles.querySelector<HTMLElement>(".box .count");
  if (count) count.textContent = waiting.length ? `${waiting.length} new` : "";
}

function layout(force = false): void {
  if (pointerOver && !force) {
    layoutWaiting = true;
    return;
  }
  layoutWaiting = false;
  if (!gathered || orderTimer) {
    place(tiles, order.flatMap(withWords));
    return;
  }
  const g = gathered;
  const inFrame = [g.tile, ...g.related].flatMap((id) => sized(id, id === g.tile ? "large" : "card") ?? []);
  place(frame, [frameLabel, ...inFrame]);
  const rest = order.filter((id) => id !== g.tile && !g.related.includes(id) && !waiting.includes(id));
  const restSize = (id: string) => (pinned.has(id) ? talkSize.get(id) ?? "sticker" : "sticker");
  place(tiles, [frame, ...rest.flatMap((id) => sized(id, restSize(id)) ?? [])]);
  showCount();
}

// The frame of the gathered tiles is one node, so laying out again keeps what is inside it.
const frame = node("div", "box");
const frameLabel = node("div", "label", "Gathered");
frameLabel.append(node("span", "count"));

function isWord(id: string): boolean {
  return talkSize.get(id) === "word";
}

function withWords(id: string): HTMLElement[] {
  const host = Object.keys(near).find((h) => [...near[h].above, ...near[h].below].includes(id));
  if (isWord(id) && host && !isWord(host)) return [];
  const box = sized(id, talkSize.get(id) ?? "sticker");
  if (!box) return [];
  if (wordHost.delete(id)) changedAt.set(id, performance.now());
  const beside = near[id];
  if (!beside || isWord(id)) return [box];
  const row = (ids: string[]) => {
    const words = node("div", "words");
    for (const w of ids.filter(isWord)) {
      const word = sized(w, "word");
      if (!word) continue;
      // A word that moved to another tile may have moved under the pointer.
      if (wordHost.get(w) !== id) changedAt.set(w, performance.now());
      wordHost.set(w, id);
      words.append(word);
    }
    return words;
  };
  const group = node("div", "near");
  group.append(row(beside.above), box, row(beside.below));
  return [group];
}

function liveTile(t: Tile): HTMLElement {
  const box = tileNode(t);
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
    tileNodes.delete(id);
    order = order.filter((o) => o !== id);
    waiting = waiting.filter((o) => o !== id);
    pinned.delete(id);
  }
  if (m.op !== "remove") talkSize.set(id, String(m.size));
  // The parts of a tile you divided show at once; the tile goes last, after its parts came.
  // A tile you dismissed goes at once too.
  const yours = m.op === "remove" && (dividing === id || dismissing === id);
  if (m.op === "add" && waiting.includes(id)) showCount();
  else layout(yours);
  if (yours) dividing = dismissing = null;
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
  let part = box.querySelector<HTMLElement>(".details.streaming");
  if (m.clear === true) {
    part?.remove();
    return;
  }
  if (!part) {
    part = node("div", "details streaming");
    part.append(node("p", "explain", ""));
    box.append(part);
  }
  part.querySelector(".explain")?.append(String(m.more));
}

function showPin(m: Message): void {
  const id = String(m.tile);
  if (m.on === true) pinned.add(id);
  else pinned.delete(id);
  tileNodes.get(id)?.classList.toggle("pinned", m.on === true);
}

function showFocus(m: Message): void {
  gathered = typeof m.tile === "string" ? { tile: m.tile, related: m.related as string[] } : null;
  if (!gathered) waiting = [];
  stopOrderTimer();
  if (gathered && gathered.related.length > 1) orderTimer = window.setTimeout(orderCame, ORDER_WAIT_MS);
  layout(true); // your own click never waits for the pointer to leave
}

// The frame shows once, in the order that came in time: nothing moves under your eyes later.
function orderCame(m?: Message): void {
  if (m && (!orderTimer || gathered?.tile !== m.tile)) return;
  if (m && gathered && Array.isArray(m.related)) gathered.related = m.related as string[];
  stopOrderTimer();
  layout(true);
}

function setCanUndo(can: boolean): void {
  canUndo = can;
  showUndo();
}

function showUndo(): void {
  el("undo_dismiss").hidden = !inMeeting || !canUndo;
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

// The name turns into a field in place: Enter or leaving it names the voice, Esc keeps the name.
function nameVoice(name: HTMLElement, voice: string): void {
  if (name.querySelector("input")) return;
  const before = name.textContent ?? "";
  const field = document.createElement("input");
  field.value = before.replace(/\?$/, "");
  field.setAttribute("aria-label", "Name for this voice");
  name.replaceChildren(field);
  field.focus();
  field.select();
  let done = false;
  const finish = (keep: boolean) => {
    if (done) return;
    done = true;
    const label = field.value.trim();
    name.textContent = before;
    if (keep && label && label !== before) send({ type: "label_voice", voice, name: label });
  };
  field.addEventListener("keydown", (event) => {
    if (event.key === "Enter") finish(true);
    if (event.key === "Escape") finish(false);
    event.stopPropagation();
  });
  field.addEventListener("blur", () => finish(true));
}

// The summary is Markdown written by a model: headings, lists and bold are drawn, a link shows
// its words. Everything goes in through textContent.
function inline(text: string): Node[] {
  const out: Node[] = [];
  for (const part of text.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").split(/(\*\*[^*]+\*\*)/)) {
    if (!part) continue;
    out.push(part.startsWith("**") && part.endsWith("**") ? node("strong", "", part.slice(2, -2)) : document.createTextNode(part));
  }
  return out;
}

function summaryNodes(markdown: string): HTMLElement[] {
  const out: HTMLElement[] = [];
  let list: HTMLElement | null = null;
  for (const raw of markdown.split("\n")) {
    const line = raw.trim();
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const item = line.match(/^[-*]\s+(.*)$/);
    if (item) {
      if (!list) out.push((list = node("ul", "")));
      const li = node("li", "");
      li.append(...inline(item[1]));
      list.append(li);
      continue;
    }
    list = null;
    if (heading) out.push(node("h3", "", heading[1]));
    else if (line) {
      const p = node("p", "");
      p.append(...inline(line));
      out.push(p);
    }
  }
  return out;
}

function showTalk(sections: Talk[]): void {
  talk.replaceChildren(
    ...sections.map((s) => {
      const part = node("div", "part");
      const head = node("div", "divider", s.title);
      head.style.paddingLeft = `${(s.level - 1) * 16 + 8}px`;
      part.append(head);
      for (const p of s.phrases) {
        const row = node("div", p.speaker === "me" ? "phrase me" : "phrase");
        const name = node("span", "name", p.name);
        if (p.voice) {
          // Voices are labelled here, after the meeting: the label goes to all its phrases.
          const voice = p.voice;
          row.dataset.voice = voice;
          name.classList.add("voice");
          name.title = "Click to name this voice";
          name.addEventListener("click", () => nameVoice(name, voice));
        }
        row.append(node("span", "time", p.t), name, node("span", "text", p.text));
        part.append(row);
      }
      return part;
    }),
  );
}

function showVoice(m: Message): void {
  for (const name of talk.querySelectorAll<HTMLElement>(`[data-voice="${CSS.escape(String(m.voice))}"] .name`)) {
    name.textContent = String(m.name);
  }
}

// Your name said in the talk flashes red; a notice of the hub shows in amber and stays still.
function showAlert(label: string, text: string, info = false): void {
  alertBar.replaceChildren(node("span", "label", label), document.createTextNode(text));
  alertBar.classList.toggle("info", info);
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

function showDone(m: Message): void {
  el("done").classList.add("show");
  offer = null;
  showOffer();
  el("done-head").textContent = m.waiting
    ? "Meeting ended. Its files are written once the kept sound has its text."
    : m.folder
      ? "Meeting ended."
      : "Private meeting ended. Nothing was stored.";
  el("done-folder").textContent = m.folder ? `Files: ${String(m.folder)}` : "";
  el("done-where").hidden = !m.folder;
  el("copy_folder").textContent = "Copy path";
  el("done-text").replaceChildren(...summaryNodes(String(m.summary ?? "")));
  // A private call has no folder, so no report.
  el("report-row").hidden = !m.folder;
  el("report-path").textContent = "";
  showTalk((m.sections as Talk[] | undefined) ?? []);
  el("talk-title").hidden = !talk.childElementCount;
  clearLive();
}

function receive(m: Message): void {
  switch (m.type) {
    case "state": showState(m); break;
    case "reset":
      clearLive();
      expanded.clear();
      tileNodes.clear();
      order = [];
      talkSize.clear();
      gathered = null;
      stopOrderTimer();
      canUndo = false;
      undoAt = null;
      pinned.clear();
      waiting = [];
      near = {};
      wordHost.clear();
      asked.clear();
      sectionCount = 0;
      resetCoding();
      resetDebug();
      talk.replaceChildren();
      el("done").classList.remove("show");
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
    case "alert": showAlert("Said your name", String(m.text)); break;
    case "store_off": showAlert("No tiles from the knowledge base:", String(m.reason), true); break;
    case "mark":
      if (m.mark === "question_to_me") asked.add(Number(m.phrase));
      break;
    case "outline_view": showOutline(m.sections as Section[]); break;
    case "coding": showCoding(m); break;
    case "coding_text": streamCoding(m); break;
    case "done": showDone(m); break;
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
  el("undo_section").hidden = !inMeeting || sectionCount < 2;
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
  window.clearTimeout(titleTimer);
  offer = titleValue();
  send({ type: "start", title: offer, agenda: el<HTMLTextAreaElement>("agenda").value, ...preset() });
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
      armed = { id, timer: window.setTimeout(disarm, CONFIRM_MS), label };
      return;
    }
    disarm();
    send({ type: "action", name: id });
  });
}

el("help_open").addEventListener("click", toggleHelp);
for (const id of ["confirm_cpu", "dismiss_cpu", "always_hq"]) el(id).addEventListener("click", () => send({ type: id }));
el("undo_dismiss").addEventListener("click", undoDismiss);
el("start").addEventListener("click", start);
el("debug_open").addEventListener("pointerdown", (event) => event.preventDefault()); // keeps the focus where it was
el("debug_open").addEventListener("click", toggleDebug);
el("report").addEventListener("click", () => send({ type: "report", full: false }));
el("report_full").addEventListener("click", () => send({ type: "report", full: true }));
// A title you used before brings its last preset once you stop typing (win-11); an untitled
// call is named from its talk after it ends.
el("title").addEventListener("input", () => {
  window.clearTimeout(titleTimer);
  titleTimer = window.setTimeout(() => {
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
el("copy_folder").addEventListener("click", () => {
  const path = (el("done-folder").textContent ?? "").replace(/^Files: /, "");
  navigator.clipboard.writeText(path).then(
    () => { el("copy_folder").textContent = "Copied"; },
    () => { el("copy_folder").textContent = "Could not copy"; },
  );
});
for (const id of ["profile", "kind", "pack"]) el(id).addEventListener("change", askBrief);
el("callpack").addEventListener("change", () => send({ type: "pack", pack: el<HTMLSelectElement>("callpack").value }));
tiles.addEventListener("pointerenter", () => { pointerOver = true; });
tiles.addEventListener("pointerover", (event) => {
  hovered = tileAt(event);
  if (hovered) pointedAt(hovered);
});
tiles.addEventListener("pointerleave", () => {
  pointerOver = false;
  hovered = null;
  if (layoutWaiting) layout();
});
tiles.addEventListener("click", (event) => {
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
    send({ type: "focus", tile: gathered?.tile === id ? null : id });
  }, DOUBLE_CLICK_MS);
});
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
    if (gathered) send({ type: "focus", tile: null });
    el("help").hidden = true;
  }
  if (event.key === "`" && inMeeting && !typing) toggleDebug();
  if (event.key === "?" && !typing) toggleHelp();
  if (canUndo && inMeeting && !typing && (event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "z") {
    undoDismiss();
  }
  // Plain letters only: Ctrl+W would close the browser tab.
  const plain = !typing && !event.ctrlKey && !event.metaKey && !event.altKey;
  if (plain) codingKey(event.key.toLowerCase());
  if (hovered && inMeeting && plain && tileNodes.has(hovered)) {
    if (event.key === "p" || event.key === "P") send({ type: "pin", tile: hovered });
    if (event.key === "Delete") send({ type: "dismiss", tile: hovered });
  }
});
connect();
