// Runs in the bound tab, in the extension's own world. Sends the page's visible text, the editor's
// full code (asked from the page-world reader), and where you are working: the focused field, the
// cursor line, the lines changed since binding, and the selection. Text a person cannot see is
// dropped, since a page may hide instructions aimed at a model.

(() => {
  const g = globalThis as Record<string, unknown>;
  const nonce = String(g.suflerNonce ?? "");
  if (!nonce) return;
  // Bound again after an unbind: the reader already here starts over, with a new baseline.
  if (typeof g.suflerRestart === "function") {
    (g.suflerRestart as () => void)();
    return;
  }

  const QUIET_MS = 800; // send once typing pauses
  const MAX_WAIT_MS = 3000; // and at least this often while it goes on
  const SKIP = new Set(["SCRIPT", "STYLE", "NOSCRIPT", "TEMPLATE", "TEXTAREA", "INPUT", "SELECT", "SVG"]);
  const EDITORS = ".monaco-editor, .cm-editor, .ace_editor";
  // Zero-width, direction-control and Unicode tag characters carry text nobody sees.
  const INVISIBLE = /[\u200B-\u200F\u202A-\u202E\u2060-\u2064\u2066-\u2069\uFEFF]|[\u{E0000}-\u{E007F}]/gu;

  type Rgba = [number, number, number, number];

  function rgba(color: string): Rgba | null {
    const m = color.match(/rgba?\(([^)]+)\)/);
    if (!m) return null;
    const parts = m[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2], parts.length > 3 ? parts[3] : 1];
  }

  function background(el: Element | null): Rgba {
    for (let e = el; e; e = e.parentElement) {
      const bg = rgba(style(e).backgroundColor);
      if (bg && bg[3] > 0.5) return bg;
    }
    return [255, 255, 255, 1];
  }

  const seen = new Map<Element, boolean>();
  // Ancestors are asked for their style once per read, not once per text node under them.
  const styles = new Map<Element, CSSStyleDeclaration>();
  function style(el: Element): CSSStyleDeclaration {
    let found = styles.get(el);
    if (!found) {
      found = getComputedStyle(el);
      styles.set(el, found);
    }
    return found;
  }

  function styleHidden(el: Element): boolean {
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true, contentVisibilityAuto: true })) {
      return true;
    }
    let opacity = 1;
    for (let e: Element | null = el; e; e = e.parentElement) {
      opacity *= Number(style(e).opacity);
    }
    if (opacity < 0.1) return true;
    const own = style(el);
    if (parseFloat(own.fontSize) < 4) return true;
    const fg = rgba(own.color);
    if (!fg || fg[3] < 0.1) return true;
    const bg = background(el);
    return Math.abs(fg[0] - bg[0]) + Math.abs(fg[1] - bg[1]) + Math.abs(fg[2] - bg[2]) < 40;
  }

  // What is left of the text box inside every ancestor that clips it; a sliver under 2 px is gone.
  function clippedAway(rect: DOMRect, el: Element): boolean {
    const doc = document.documentElement;
    let [left, top, right, bottom] = [rect.left, rect.top, rect.right, rect.bottom];
    right = Math.min(right, doc.scrollWidth - scrollX);
    left = Math.max(left, -scrollX);
    top = Math.max(top, -scrollY);
    for (let e: Element | null = el; e && e !== document.body; e = e.parentElement) {
      const css = style(e);
      // A scrolling panel does not hide what you can scroll to; hidden or clipped overflow does.
      const cuts = /hidden|clip/.test(css.overflow) || css.clip !== "auto" || css.clipPath !== "none";
      if (!cuts) continue;
      const box = e.getBoundingClientRect();
      [left, top, right, bottom] = [
        Math.max(left, box.left),
        Math.max(top, box.top),
        Math.min(right, box.right),
        Math.min(bottom, box.bottom),
      ];
    }
    return right - left < 2 || bottom - top < 2;
  }

  function covered(rect: DOMRect, el: Element): boolean {
    const x = rect.left + rect.width / 2;
    const y = rect.top + rect.height / 2;
    if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight) return false; // can't tell off screen
    const top = document.elementFromPoint(x, y);
    return top !== null && top !== el && !el.contains(top) && !top.contains(el);
  }

  function visible(node: Text): boolean {
    const el = node.parentElement;
    if (!el) return false;
    let hidden = seen.get(el);
    if (hidden === undefined) {
      hidden = styleHidden(el);
      seen.set(el, hidden);
    }
    if (hidden) return false;
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = Array.from(range.getClientRects()).filter((r) => r.width >= 1 && r.height >= 1);
    if (rects.length === 0) return false;
    return rects.some((r) => !clippedAway(r, el) && !covered(r, el));
  }

  function block(el: Element): Element {
    for (let e: Element | null = el; e; e = e.parentElement) {
      if (style(e).display !== "inline") return e;
    }
    return document.body;
  }

  function pageText(): { text: string; hidden: number } {
    seen.clear();
    styles.clear();
    const parts: string[] = [];
    let hidden = 0;
    let last: Element | null = null;
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        const el = node.parentElement;
        if (!el || el.closest(EDITORS)) return NodeFilter.FILTER_REJECT;
        for (let e: Element | null = el; e; e = e.parentElement) {
          if (SKIP.has(e.tagName.toUpperCase())) return NodeFilter.FILTER_REJECT;
        }
        return node.textContent?.trim() ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
      },
    });
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      const node = n as Text;
      if (!visible(node)) {
        hidden++;
        continue;
      }
      // Kept as written inside a block, so a word split by an invisible character joins again.
      const text = (node.textContent ?? "").replace(INVISIBLE, "");
      const b = block(node.parentElement as Element);
      parts.push(last && b !== last ? "\n" + text : text);
      last = b;
    }
    const lines = parts.join("").split("\n").map((line) => line.replace(/\s+/g, " ").trim());
    return { text: lines.filter(Boolean).join("\n"), hidden };
  }

  function editorCode(): Promise<Found | null> {
    return new Promise((resolve) => {
      const done = (e: Event) => {
        document.removeEventListener(`sufler-code-${nonce}`, done);
        try {
          resolve(JSON.parse(String((e as CustomEvent).detail)) as Found | null);
        } catch {
          resolve(null);
        }
      };
      document.addEventListener(`sufler-code-${nonce}`, done);
      document.dispatchEvent(new CustomEvent(`sufler-ask-${nonce}`));
      setTimeout(() => resolve(null), 500);
    });
  }

  function plainField(): Found | null {
    const el = document.activeElement;
    if (!(el instanceof HTMLTextAreaElement)) return null;
    const before = el.value.slice(0, el.selectionStart ?? 0);
    return {
      editor: "textarea",
      code: el.value,
      language: "",
      cursor_line: before.split("\n").length,
      selection: el.value.slice(el.selectionStart ?? 0, el.selectionEnd ?? 0),
    };
  }

  function describe(el: Element | null): string {
    if (!el || el === document.body) return "";
    const editor = el.closest(EDITORS);
    if (editor) return "editor";
    const label = el.getAttribute("aria-label") ?? el.getAttribute("name") ?? el.id;
    return `${el.tagName.toLowerCase()}${label ? ` ${label.slice(0, 80)}` : ""}`;
  }

  // The changed lines between the code at binding and now, as a first and last line of the new code.
  function changed(before: string, after: string): [number, number] | null {
    if (before === after) return null;
    const a = before.split("\n");
    const b = after.split("\n");
    let start = 0;
    while (start < a.length && start < b.length && a[start] === b[start]) start++;
    let endA = a.length - 1;
    let endB = b.length - 1;
    while (endA >= start && endB >= start && a[endA] === b[endB]) {
      endA--;
      endB--;
    }
    const last = Math.max(endB, start) + 1;
    return [Math.min(start + 1, b.length), Math.min(last, b.length)];
  }

  let first: string | null = null;
  let sent = "";
  let timer: number | undefined;
  let waitingSince = 0;

  async function read(): Promise<void> {
    timer = undefined;
    waitingSince = 0;
    if (document.hidden) return;
    const { text, hidden } = pageText();
    const found = (await editorCode()) ?? plainField();
    const code = found?.code ?? "";
    if (first === null && found) first = code;
    const selection = found?.selection || String(getSelection() ?? "");
    const msg: Record<string, unknown> = {
      type: "task",
      text,
      hidden,
      code,
      editor: found?.editor ?? "",
      language: found?.language ?? "",
      cursor_line: found?.cursor_line || undefined,
      edited: first !== null ? changed(first, code) ?? undefined : undefined,
      selection: selection.replace(INVISIBLE, ""),
      focus: describe(document.activeElement),
    };
    const key = JSON.stringify(msg);
    if (key === sent) return;
    sent = key;
    // A hub that was not reached gets it again with the next change, click or scroll.
    if ((await chrome.runtime.sendMessage(msg)) !== true && sent === key) sent = "";
  }

  // A hidden tab is not read: reading walks the whole page. It is read once when it shows again.
  function soon(): void {
    if (document.hidden) return;
    const now = Date.now();
    if (!waitingSince) waitingSince = now;
    if (timer !== undefined) clearTimeout(timer);
    const wait = now - waitingSince >= MAX_WAIT_MS ? 0 : QUIET_MS;
    timer = setTimeout(() => void read(), wait) as unknown as number;
  }

  // An editor's blinking cursor changes a class every half second: attribute changes inside an
  // editor do not start a read. Its text changes do, also those typed by someone else.
  const observer = new MutationObserver((changes) => {
    if (changes.some((c) => c.type !== "attributes" || !(c.target as Element).closest(EDITORS))) soon();
  });
  const EVENTS = ["input", "keyup", "selectionchange", "focusin", "mouseup", "scroll", "visibilitychange"];
  function listen(): void {
    observer.observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
      // The attributes that show or hide text; others (data-*, aria state) change no text.
      attributeFilter: ["class", "style", "hidden", "open"],
    });
    for (const type of EVENTS) document.addEventListener(type, soon, true);
  }
  // Unbound, the tab is not read at all: each read walks the whole page.
  g.suflerStop = () => {
    observer.disconnect();
    for (const type of EVENTS) document.removeEventListener(type, soon, true);
    clearTimeout(timer);
    timer = undefined;
    waitingSince = 0;
  };
  g.suflerRestart = () => {
    (g.suflerStop as () => void)();
    first = null;
    sent = "";
    listen();
    void read();
  };
  listen();
  void read();
})();
