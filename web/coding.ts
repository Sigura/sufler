// The coding space: a tab per task, in the order they came; one is in front.

import { el, inMeeting, node, patch } from "./common.js";
import type { Message, Part } from "./common.js";

interface CodeTab { id: string; title: string; source: string; text: string; versions: number; changes: string[];
  solution: string; streaming: string; unsolved: boolean; marked: number; size: string; code: string }

const codeTabs = new Map<string, CodeTab>();

let codeOrder: string[] = [];

let frontTab: string | null = null;

let codingView = false;

const unseen = new Set<string>();

const closedTabs: CodeTab[] = [];  // Undo close brings back the last one first

// A block's type size is chosen once, from its length, in 3 steps, and never changes after.
function sizeFor(text: string): string {
  return text.length < 300 ? "size-l" : text.length < 1500 ? "size-m" : "size-s";
}

const FENCE = /```[\w+-]*\n?/;

// A solution is text with fenced code blocks: the code goes in <pre>, all through textContent.
function solutionNodes(text: string): HTMLElement[] {
  return text.split(FENCE).map((part, i) => {
    if (i % 2) {
      const pre = node("pre", "");
      pre.append(node("code", "", part.replace(/\n$/, "")));
      return pre;
    }
    return node("p", "", part.trim());
  }).filter((n) => n.textContent);
}

// Which of your lines are not in the solution's code, by the longest common run of lines; spaces
// at the ends and blank lines do not count.
function differing(mine: string[], theirs: string[]): Set<number> {
  const a = mine.map((l) => l.trim()), b = theirs.map((l) => l.trim()).filter(Boolean);
  const run: number[][] = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--)
    for (let j = b.length - 1; j >= 0; j--)
      run[i][j] = a[i] === b[j] ? run[i + 1][j + 1] + 1 : Math.max(run[i + 1][j], run[i][j + 1]);
  const out = new Set<number>();
  let i = 0, j = 0;
  while (i < a.length) {
    if (!a[i]) i++;
    else if (j < b.length && a[i] === b[j]) { i++; j++; }
    else if (j < b.length && run[i + 1][j] < run[i][j + 1]) j++;
    else out.add(i++);
  }
  return out;
}

function yourCode(t: CodeTab): HTMLElement {
  const lines = t.code.replace(/\n$/, "").split("\n");
  const block = t.solution.split(FENCE)[1];
  const differs = block === undefined ? new Set<number>() : differing(lines, block.split("\n"));
  const box = node("div", "mine");
  const label = block === undefined ? "Your code" : differs.size ? `Your code · ${differs.size} of ${lines.length} lines differ from the solution` : "Your code · matches the solution";
  box.append(node("div", "source", label));
  const pre = node("pre", "");
  lines.forEach((line, i) => pre.append(node("div", differs.has(i) ? "differs" : "", line || " ")));
  box.append(pre);
  return box;
}

export function showCodeButtons(): void {
  const open = openTabs();
  const button = el("code_view");
  // The view stays open with its last tab closed, so Undo close and the way back remain.
  button.hidden = !inMeeting || (codeTabs.size === 0 && !codingView);
  button.textContent = codingView ? "Questions" : "Code";
  button.append(node("span", "count", codingView || !open.length ? "" : String(open.length)));
  button.classList.toggle("badge", !codingView && unseen.size > 0);
  el("next_task").hidden = !codingView || open.length < 2;
  el("undo_close").hidden = !codingView || closedTabs.length === 0;
  document.querySelector("main")?.classList.toggle("coding", codingView && inMeeting);
}

function codeTab(t: CodeTab): HTMLElement {
  const tab = node("div", t.id === frontTab ? "tab front" : "tab");
  const name = node("button", "name");
  name.dataset.tab = t.id;
  if (unseen.has(t.id)) name.append(node("span", "new"));
  name.append(node("span", "", t.title));
  const close = node("button", "close", "×");
  close.dataset.close = t.id;
  close.title = "Close this tab (W)";
  close.setAttribute("aria-label", `Close ${t.title}`);
  tab.append(name, close);
  return tab;
}

function showCode(): void {
  const open = openTabs();
  if (frontTab === null || !codeTabs.has(frontTab)) frontTab = open[0] ?? null;
  if (codingView && frontTab) unseen.delete(frontTab);
  patch(el("code-tabs"), open.map((id) => {
    const t = codeTabs.get(id) as CodeTab;
    return { key: id, sig: JSON.stringify([t.title, id === frontTab, unseen.has(id)]), make: () => codeTab(t) };
  }));
  const t = frontTab ? codeTabs.get(frontTab) : undefined;
  const parts: Part[] = [];
  if (t) {
    const from = { extension: "from the bound tab", screenshot: "from a screenshot", speech: "heard" };
    const version = t.versions > 1 ? ` · version ${t.versions}` : "";
    const source = `${from[t.source as keyof typeof from] ?? t.source}${version}`;
    // Each key carries the tab, so another tab in front replaces every part.
    const key = (name: string): string => `${t.id}:${name}`;
    parts.push({ key: key("source"), sig: source, make: () => node("div", "source", source) });
    if (t.marked) {
      const marked = `shown again ${t.marked}×`;
      parts.push({ key: key("marked"), sig: marked, make: () => node("div", "marked", marked) });
    }
    parts.push({ key: key("task"), sig: t.text, make: () => node("div", `task ${t.size}`, t.text) });
    if (t.changes.length) {
      parts.push({ key: key("changes"), sig: t.changes.join("\n"), make: () => {
        const changes = node("div", "changes");
        for (const line of t.changes) changes.append(node("div", line.startsWith("+") ? "add" : "del", line));
        return changes;
      } });
    }
    const text = t.solution || t.streaming;
    parts.push({ key: key("solution"), sig: text || String(t.unsolved), make: () => {
      const solution = node("div", "solution size-m");
      if (text) solution.append(...solutionNodes(text));
      else solution.append(node("p", "waiting", t.unsolved ? "No model answered. The Debug panel (`) shows each call and its error." : "Solving…"));
      return solution;
    } });
    if (t.code) parts.push({ key: key("mine"), sig: `${t.code}\0${t.solution}`, make: () => yourCode(t) });
  }
  patch(el("code-body"), parts);
  showCodeButtons();
}

function openTabs(): string[] {
  return codeOrder.filter((id) => codeTabs.has(id));
}

// A new task or version waits behind a badge unless its tab is in front of you; a closed one
// gets no badge.
function markUnseen(id: string): void {
  if (codeTabs.has(id) && (!codingView || frontTab !== id)) unseen.add(id);
}

// A closed tab keeps getting its updates, so Undo close brings it back as it is now.
function knownTab(id: string): CodeTab | undefined {
  return codeTabs.get(id) ?? closedTabs.find((c) => c.id === id);
}

export function showCoding(m: Message): void {
  const id = String(m.tab);
  const t = knownTab(id);
  if (m.op === "tab") {
    const text = String(m.text ?? "");
    codeTabs.set(id, { id, title: String(m.title), source: String(m.source), text, versions: 1, changes: [],
      solution: "", streaming: "", unsolved: false, marked: 0, size: sizeFor(text), code: String(m.code ?? "") });
    codeOrder.push(id);
    // A new task waits behind a badge; the tab you read stays in front.
    if (frontTab === null) frontTab = id;
    markUnseen(id);
  } else if (!t) {
    return;
  } else if (m.op === "version") {
    Object.assign(t, { text: String(m.text), versions: t.versions + 1, changes: (m.changes as string[]) ?? [],
      solution: "", streaming: "", unsolved: false });
    markUnseen(id);
  } else if (m.op === "same") {
    t.marked += 1;
  } else if (m.op === "code") {
    t.code = String(m.code ?? "");
  } else if (m.op === "solution") {
    Object.assign(t, { solution: String(m.text), streaming: "" });
  } else if (m.op === "unsolved") {
    t.unsolved = true;
  }
  showCode();
}

export function streamCoding(m: Message): void {
  const t = knownTab(String(m.tab));
  if (!t) return;
  t.streaming = m.clear === true ? "" : t.streaming + String(m.more ?? "");
  // A solution comes in thousands of pieces: it is drawn once a frame, and only while you see
  // it. Opening the view or another tab draws it in full.
  if (t.id === frontTab && codingView && !streamFrame) {
    streamFrame = requestAnimationFrame(() => {
      streamFrame = 0;
      showCode();
    });
  }
}

let streamFrame = 0;

// The page lays the tiles out again when the view changes: the coding view opens a gathered
// tile in the details columns instead of a frame among the tiles.
let viewChanged = (): void => {};

export function onViewChange(f: () => void): void {
  viewChanged = f;
}

export function inCodingView(): boolean {
  return codingView && inMeeting;
}

function toggleCodeView(): void {
  codingView = !codingView;
  showCode();
  viewChanged();
}

function nextTask(): void {
  const open = openTabs();
  frontTab = open[(open.indexOf(frontTab ?? "") + 1) % open.length] ?? null;
  showCode();
}

// Closed here only: the log keeps the task, and Undo close brings the tab back.
function closeTab(id: string): void {
  const t = codeTabs.get(id);
  if (!t) return;
  closedTabs.push(t);
  codeTabs.delete(id);
  if (frontTab === id) frontTab = null;
  showCode();
}

el("code_view").addEventListener("click", toggleCodeView);

el("next_task").addEventListener("click", nextTask);

el("code-tabs").addEventListener("click", (event) => {
  const target = event.target as HTMLElement;
  const close = target.closest<HTMLElement>("[data-close]")?.dataset.close;
  if (close) {
    closeTab(close);
    return;
  }
  const id = target.closest<HTMLElement>("[data-tab]")?.dataset.tab;
  if (id) {
    frontTab = id;
    showCode();
  }
});

el("undo_close").addEventListener("click", () => {
  const t = closedTabs.pop();
  if (t) {
    codeTabs.set(t.id, t);
    frontTab = t.id;
  }
  showCode();
});

export function resetCoding(): void {
  codeTabs.clear();
  codeOrder = [];
  frontTab = null;
  closedTabs.length = 0;
  codingView = false;
  unseen.clear();
  showCode();
  viewChanged();
}

// C, N and W, as plain letters.
export function codingKey(key: string): void {
  if (!inMeeting || (codeTabs.size === 0 && !codingView)) return;
  if (key === "c") toggleCodeView();
  if (key === "n" && codingView) nextTask();
  if (key === "w" && codingView && frontTab) closeTab(frontTab);
}
