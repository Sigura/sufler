// The view after the meeting: the summary, the transcript, whose voices you can name, and the
// report.

import { el, node, send } from "./common.js";
import type { Message } from "./common.js";

interface Said { id: number; t: string; speaker: string; name: string; voice: string | null; text: string }
interface Talk { title: string; level: number; phrases: Said[] }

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
  showTalk((m.sections as Talk[] | undefined) ?? []);
  el("talk-title").hidden = !talk.childElementCount;
}

export function resetDone(): void {
  talk.replaceChildren();
  el("done").classList.remove("show");
}

el("report").addEventListener("click", () => send({ type: "report", full: false }));
el("report_full").addEventListener("click", () => send({ type: "report", full: true }));
el("copy_folder").addEventListener("click", () => {
  const path = (el("done-folder").textContent ?? "").replace(/^Files: /, "");
  navigator.clipboard.writeText(path).then(
    () => { el("copy_folder").textContent = "Copied"; },
    () => { el("copy_folder").textContent = "Could not copy"; },
  );
});
