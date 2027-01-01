// The view after the meeting: the summary, the transcript, whose voices you can name, and the
// report.

import { el, node, send } from "./common.js";
import type { Message } from "./common.js";

interface Said { id: number; t: string; speaker: string; name: string; voice: string | null; text: string; line: number }
interface Talk { title: string; level: number; phrases: Said[] }
interface Rated { id: string; kind: string; title: string; mark: string | null }

const MARKS = ["used", "not useful"];

const talk = el<HTMLDivElement>("talk");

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

// The summary is Markdown written by a model: headings, lists and bold are drawn, a link to a
// transcript line jumps to that phrase below, any other link shows its words. Everything goes in
// through textContent.
function inline(text: string): Node[] {
  const out: Node[] = [];
  for (const part of text.split(/(\*\*[^*]+\*\*|\[[^\]]*\]\([^)]*\))/)) {
    if (!part) continue;
    const link = part.match(/^\[([^\]]*)\]\(([^)]*)\)$/);
    const line = link?.[2].match(/^transcript\.md#L(\d+)$/);
    if (link && line) {
      const jump = node("button", "jump", link[1]);
      jump.dataset.line = line[1];
      jump.title = "Show this phrase in the transcript";
      out.push(jump);
    } else if (link) out.push(document.createTextNode(link[1]));
    else if (part.startsWith("**") && part.endsWith("**")) out.push(node("strong", "", part.slice(2, -2)));
    else out.push(document.createTextNode(part));
  }
  return out;
}

function jumpTo(line: string): void {
  const row = talk.querySelector<HTMLElement>(`.phrase[data-line="${CSS.escape(line)}"]`);
  if (!row) return;
  row.scrollIntoView({ block: "center" });
  row.classList.remove("found");
  void row.offsetWidth; // restarts the highlight when the same line is asked again
  row.classList.add("found");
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
        row.dataset.line = String(p.line);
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

// Tiles that were a card or larger and the coding tabs: a click, pin or dismiss marked some in
// the call; you mark the rest, and may change any.
function showRatings(items: Rated[]): void {
  const list = el("ratings");
  list.replaceChildren(
    ...items.map((r) => {
      const row = node("div", "rated");
      row.dataset.id = r.id;
      row.append(node("span", "kind", r.kind === "tab" ? "Tab" : "Tile"), node("span", "title", r.title));
      for (const mark of MARKS) {
        const button = node("button", "", mark === "used" ? "Used" : "Not useful");
        button.dataset.mark = mark;
        button.setAttribute("aria-pressed", String(r.mark === mark));
        row.append(button);
      }
      return row;
    }),
  );
  el("ratings-title").hidden = !items.length;
  const left = items.filter((r) => !r.mark).length;
  el("ratings-left").textContent = left ? `${left} to mark` : "";
}

export function showRated(m: Message): void {
  const row = el("ratings").querySelector<HTMLElement>(`.rated[data-id="${CSS.escape(String(m.id))}"]`);
  for (const button of row?.querySelectorAll<HTMLElement>("button") ?? []) {
    button.setAttribute("aria-pressed", String(button.dataset.mark === m.mark));
  }
  const left = [...el("ratings").querySelectorAll(".rated")].filter((r) => !r.querySelector('[aria-pressed="true"]')).length;
  el("ratings-left").textContent = left ? `${left} to mark` : "";
}

export function showVoice(m: Message): void {
  for (const name of talk.querySelectorAll<HTMLElement>(`[data-voice="${CSS.escape(String(m.voice))}"] .name`)) {
    name.textContent = String(m.name);
  }
}

export function showDone(m: Message): void {
  el("done").classList.add("show");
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
  showRatings((m.ratings as Rated[] | undefined) ?? []);
  showTalk((m.sections as Talk[] | undefined) ?? []);
  el("talk-title").hidden = !talk.childElementCount;
}

export function resetDone(): void {
  talk.replaceChildren();
  el("ratings").replaceChildren();
  el("done").classList.remove("show");
}

el("done-text").addEventListener("click", (event) => {
  const line = (event.target as HTMLElement).closest<HTMLElement>("button.jump")?.dataset.line;
  if (line) jumpTo(line);
});
el("ratings").addEventListener("click", (event) => {
  const button = (event.target as HTMLElement).closest<HTMLElement>("button[data-mark]");
  const id = button?.closest<HTMLElement>(".rated")?.dataset.id;
  if (button && id) send({ type: "rate", id, mark: button.dataset.mark });
});
el("report").addEventListener("click", () => send({ type: "report", full: false }));
el("report_full").addEventListener("click", () => send({ type: "report", full: true }));
el("copy_folder").addEventListener("click", () => {
  const path = (el("done-folder").textContent ?? "").replace(/^Files: /, "");
  navigator.clipboard.writeText(path).then(
    () => { el("copy_folder").textContent = "Copied"; },
    () => { el("copy_folder").textContent = "Could not copy"; },
  );
});
