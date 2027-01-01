// The outline of the talk in the left column and the strip above the tiles, and the subtitle
// strip of others' translated speech.

import { el, node, patch } from "./common.js";
import type { Message } from "./common.js";

export interface Section { id: number; title: string; level: number; open: boolean; grey: boolean; t: string; phrases: number; lines: string[] }

const outline = el<HTMLElement>("outline");
const strip = el<HTMLDivElement>("strip");
const subtitles = el<HTMLDivElement>("subtitles");
const expanded = new Set<number>();
let outlineSections: Section[] = [];

export function resetOutline(): void {
  expanded.clear();
}

export function clearOutline(): void {
  for (const area of [outline, strip, subtitles]) area.replaceChildren();
}

// The left column is the history: top-level sections the talk has left, each with its compact
// lines; a click shows its subsections. The open section and its subsections are a strip of
// titles above the tiles, followed by the agenda items nobody has talked about yet.
// Returns how many sections there are, for the page's undo button.
export function showOutline(sections: Section[]): number {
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
  return sections.length;
}

// The subtitle strip: the last two translated phrases of others. A late one never shows.
export function showTranslation(m: Message): void {
  if (m.late || !m.text) return;
  const line = node("div", "line");
  line.append(node("span", "who", String(m.name ?? "")), node("span", "", String(m.text)));
  subtitles.append(line);
  while (subtitles.childElementCount > 2) subtitles.firstElementChild?.remove();
}
