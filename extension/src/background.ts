// The extension's service worker: binds one tab, injects the readers into it, and forwards what
// they read to the local hub. Nothing is read from a tab you did not bind (code-13), and nothing
// from a call app (code-12).

// As tasks.BLOCKED_HOSTS, which the hub enforces too, and cli.DEFAULT_PORT
// (test_extension.py checks both, and the other values copied from the hub).
const BLOCKED_HOSTS = ["meet.google.com", "teams.microsoft.com", "teams.live.com", "zoom.us"];
const DEFAULT_PORT = 8765;

interface Bound {
  tab: number;
  origin: string;
  nonce: string;
}

let socket: WebSocket | null = null;
const waiting = new Map<string, (reply: { text?: string; error?: string }) => void>();

function blocked(url: string): boolean {
  let host = "";
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return true;
  }
  return BLOCKED_HOSTS.some((b) => host === b || host.endsWith("." + b));
}

// The pages Sufler reads: web pages, outside the blocked hosts.
function readable(url: string | undefined): url is string {
  return url !== undefined && url.startsWith("http") && !blocked(url);
}

async function bound(): Promise<Bound | null> {
  const stored = await chrome.storage.session.get("bound");
  return (stored.bound as Bound | undefined) ?? null;
}

const BADGE_COLORS: Record<string, string> = { on: "#2e9d4f", off: "#d93025", no: "#d93025" };

// Set on the tab it is about, so another tab never shows the bound tab's state; green while a
// call reads it, red when the hub does not answer or the page is not read, grey otherwise.
async function badge(text: string, title: string, tabId?: number): Promise<void> {
  const where = tabId === undefined ? {} : { tabId };
  await chrome.action.setBadgeText({ text, ...where });
  if (text) await chrome.action.setBadgeBackgroundColor({ color: BADGE_COLORS[text] ?? "#6b7280", ...where });
  await chrome.action.setTitle({ title: `Sufler: ${title}`, ...where });
}

async function hubUrl(): Promise<string> {
  const { port } = await chrome.storage.local.get("port");
  return `ws://127.0.0.1:${typeof port === "number" ? port : DEFAULT_PORT}`;
}

let connecting: Promise<WebSocket> | null = null;

// One socket to the hub: callers that come while it is opening share the same attempt.
function connect(): Promise<WebSocket> {
  if (socket && socket.readyState === WebSocket.OPEN) return Promise.resolve(socket);
  connecting ??= openSocket().finally(() => {
    connecting = null;
  });
  return connecting;
}

async function openSocket(): Promise<WebSocket> {
  const ws = new WebSocket(await hubUrl());
  await new Promise<void>((resolve, reject) => {
    ws.onopen = () => resolve();
    ws.onerror = () => reject(new Error("the Sufler hub does not answer"));
  });
  ws.onmessage = (e) => {
    const msg = JSON.parse(String(e.data)) as {
      type?: string;
      call?: boolean;
      why?: string;
      id?: string;
      text?: string;
      error?: string;
    };
    if (msg.type === "image_text" && msg.id) {
      waiting.get(msg.id)?.(msg);
      waiting.delete(msg.id);
      return;
    }
    if (msg.type !== "status") return;
    const call = msg.call === true;
    void bound().then((b) => {
      if (b) void badge(call ? "on" : "idle", call ? "reading this tab for the call" : `bound; ${msg.why ?? "no call running"}`, b.tab);
    });
  };
  ws.onclose = () => {
    if (socket !== ws) return;
    socket = null;
    // A picture the hub refused as too large, or a hub that stopped, gets no reply: say so now.
    for (const [id, resolve] of waiting) {
      waiting.delete(id);
      resolve({ error: "the Sufler hub closed the connection" });
    }
  };
  ws.send(JSON.stringify({ hello: "extension" }));
  socket = ws;
  return ws;
}

// Why it could not send, or "" when it did; the tab it was for shows the failure.
async function send(msg: object, tabId?: number): Promise<string> {
  try {
    (await connect()).send(JSON.stringify(msg));
    return "";
  } catch (e) {
    await badge("off", (e as Error).message, tabId);
    return (e as Error).message;
  }
}

// Runs in the page's own world, where the editors keep their full text: Monaco, CodeMirror 6 and
// Ace draw only the lines on screen. It answers the content script's requests by an event named
// with a nonce, and only reads: no click, no edit, no clipboard (code-16).
function pageReader(nonce: string): void {
  const w = window as unknown as Record<string, any>;
  function monaco(): Found | null {
    const editors: any[] = w.monaco?.editor?.getEditors?.() ?? [];
    const ed = editors.find((e) => e.hasTextFocus?.()) ?? editors[0];
    const model = ed?.getModel?.();
    if (!model) return null;
    const sel = ed.getSelection?.();
    return {
      editor: "monaco",
      code: model.getValue(),
      language: model.getLanguageId?.() ?? "",
      cursor_line: ed.getPosition?.()?.lineNumber ?? 0,
      selection: sel ? model.getValueInRange(sel) : "",
    };
  }
  function codemirror(): Found | null {
    for (const content of Array.from(document.querySelectorAll(".cm-editor .cm-content"))) {
      const c = content as any;
      const tile = c.cmView ?? c.cmTile;
      const view = tile?.root?.view ?? tile?.view;
      if (!view?.state?.doc) continue;
      const main = view.state.selection.main;
      return {
        editor: "codemirror",
        code: view.state.doc.toString(),
        language: content.getAttribute("data-language") ?? "",
        cursor_line: view.state.doc.lineAt(main.head).number,
        selection: view.state.sliceDoc(main.from, main.to),
      };
    }
    return null;
  }
  function ace(): Found | null {
    for (const el of Array.from(document.querySelectorAll(".ace_editor"))) {
      const ed = (el as any).env?.editor;
      if (!ed) continue;
      return {
        editor: "ace",
        code: ed.getValue(),
        language: String(ed.session?.getMode?.()?.$id ?? "").replace("ace/mode/", ""),
        cursor_line: ed.getCursorPosition().row + 1,
        selection: ed.getSelectedText(),
      };
    }
    return null;
  }
  document.addEventListener(`sufler-ask-${nonce}`, () => {
    let found: Found | null = null;
    try {
      found = monaco() ?? codemirror() ?? ace();
    } catch {
      found = null;
    }
    document.dispatchEvent(new CustomEvent(`sufler-code-${nonce}`, { detail: JSON.stringify(found) }));
  });
}

// The match pattern of a page's site for a host permission; patterns carry no port.
function site(url: string): string {
  const u = new URL(url);
  return `${u.protocol}//${u.hostname}/*`;
}

async function inject(tabId: number, nonce: string): Promise<void> {
  const target = { tabId };
  await chrome.scripting.executeScript({ target, world: "MAIN", func: pageReader, args: [nonce] });
  await chrome.scripting.executeScript({
    target,
    func: (n: string) => {
      (globalThis as any).suflerNonce = n;
    },
    args: [nonce],
  });
  await chrome.scripting.executeScript({ target, files: ["dist/content.js"] });
}

async function unbind(tabId: number): Promise<void> {
  await chrome.storage.session.remove("bound");
  await badge("", "bind this tab", tabId);
  await stopReading(tabId);
}

// A page that left the site or was closed takes no script, and its reader went with it.
async function stopReading(tabId: number): Promise<void> {
  await chrome.scripting
    .executeScript({
      target: { tabId },
      func: () => {
        const stop = (globalThis as { suflerStop?: () => void }).suflerStop;
        if (stop) stop();
      },
    })
    .catch((e: Error) => console.info(`Sufler: no reader to stop in tab ${tabId}: ${e.message}`));
}

async function bind(tab: chrome.tabs.Tab): Promise<void> {
  const current = await bound();
  if (tab.id === undefined || !tab.url) return;
  if (current?.tab === tab.id) {
    await unbind(tab.id);
    return;
  }
  if (!readable(tab.url)) {
    await badge("no", "this page is not read", tab.id);
    return;
  }
  // Only one tab is bound: the one bound before loses its badge and its reader.
  if (current) {
    await badge("", "bind this tab", current.tab);
    await stopReading(current.tab);
  }
  const nonce = crypto.randomUUID();
  const b: Bound = { tab: tab.id, origin: new URL(tab.url).origin, nonce };
  await chrome.storage.session.set({ bound: b });
  await inject(tab.id, nonce);
  await badge("…", "bound; connecting to the Sufler hub", tab.id);
  await connect().catch((e: Error) => badge("off", e.message, tab.id));
}

// Shown inside the page, in a closed shadow root so the page's styles don't touch it; the text is
// copied while the page still has the focus the hotkey left it.
// One toast per page: "reading" stays until the answer takes its place.
function showCopied(text: string, error: string, note = "", pending = false): void {
  const g = globalThis as { suflerToast?: { host: HTMLElement; box: HTMLElement; timer: number } };
  let t = g.suflerToast;
  if (!t || !t.host.isConnected) {
    const host = document.createElement("div");
    const root = host.attachShadow({ mode: "closed" });
    const box = document.createElement("div");
    box.style.cssText =
      "position:fixed;right:16px;bottom:16px;z-index:2147483647;max-width:420px;padding:10px 14px;" +
      "background:#1f2937;color:#f9fafb;font:13px/1.4 sans-serif;border-radius:8px;white-space:pre-wrap;" +
      "max-height:40vh;overflow:auto;box-shadow:0 4px 16px rgba(0,0,0,.3)";
    root.append(box);
    document.documentElement.append(host);
    t = g.suflerToast = { host, box, timer: 0 };
  }
  const toast = t;
  clearTimeout(toast.timer);
  const done = (note: string) => {
    toast.box.textContent = note;
    toast.timer = setTimeout(() => toast.host.remove(), 5000) as unknown as number;
  };
  if (pending) {
    toast.box.textContent = note;
    return;
  }
  if (error) return done(`Sufler: ${error}`);
  if (note) return done(note);
  navigator.clipboard.writeText(text).then(
    () => done(`Sufler copied the text:\n${text.slice(0, 600)}`),
    () => done(`Sufler read the text, but could not copy it:\n${text.slice(0, 600)}`),
  );
}

const MIN_FONT_PX = 10; // as MIN_FONT_PX in src/sufler/images.py: text is not drawn smaller than this

interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

interface View {
  width: number; // of the viewport, in CSS pixels
  font: number; // the smallest text in `crop` (or on screen), in CSS pixels; 0 when none
  crop: Box | null; // the selection, or an image or canvas under the mouse
  media: boolean; // the crop is an image or a canvas, whose text the page does not know
}

// Runs in the page. An element under the mouse is the last one :hover matches, so no mouse
// events need watching. Text a person cannot see does not count towards the smallest font.
function measure(): View {
  const pad = 8;
  let crop: Box | null = null;
  let media = false;
  const sel = getSelection();
  if (sel && !sel.isCollapsed && sel.rangeCount > 0) {
    const r = sel.getRangeAt(0).getBoundingClientRect();
    if (r.width >= 8 && r.height >= 8) crop = r;
  }
  if (!crop) {
    const hovered = document.querySelectorAll(":hover");
    const el = hovered[hovered.length - 1];
    if (el instanceof HTMLImageElement || el instanceof HTMLCanvasElement) {
      const r = el.getBoundingClientRect();
      if (r.width >= 8 && r.height >= 8) [crop, media] = [r, true];
    }
  }
  const area = crop
    ? {
        left: Math.max(0, crop.left - pad),
        top: Math.max(0, crop.top - pad),
        right: Math.min(innerWidth, crop.right + pad),
        bottom: Math.min(innerHeight, crop.bottom + pad),
      }
    : { left: 0, top: 0, right: innerWidth, bottom: innerHeight };
  let font = 0;
  if (!media) {
    const sizes = new Map<Element, number>();
    const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(), count = 0; n && count < 20000; n = walker.nextNode(), count++) {
      const el = n.parentElement;
      if (!el || !n.textContent?.trim()) continue;
      let size = sizes.get(el);
      if (size === undefined) {
        const visible = el.checkVisibility({ opacityProperty: true, visibilityProperty: true });
        size = visible ? parseFloat(getComputedStyle(el).fontSize) : 0;
        sizes.set(el, size);
      }
      if (size < 4 || (font && size >= font)) continue; // under 4 px the reader calls it hidden
      const range = document.createRange();
      range.selectNodeContents(n);
      const inside = Array.from(range.getClientRects()).some(
        (r) => r.width >= 1 && r.right > area.left && r.left < area.right && r.bottom > area.top && r.top < area.bottom,
      );
      if (inside) font = size;
    }
  }
  return { width: innerWidth, font, crop: crop && area, media };
}

function base64(bytes: Uint8Array): string {
  let text = "";
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(text);
}

// The screenshot cropped to the selection or the image under the mouse, at one picture pixel per
// CSS pixel (a 200% screen sends a quarter of its pixels), unless that would draw the smallest
// text under MIN_FONT_PX; an image or canvas keeps the screen's pixels. min_font is that text in
// the picture's pixels, for the hub to fit the picture to each vision model.
async function prepare(tabId: number, shot: string): Promise<{ image: string; min_font?: number }> {
  // A page that takes no script (the PDF viewer, an error page) is sent as the screen shows it.
  const view = await chrome.scripting.executeScript({ target: { tabId }, func: measure }).then(
    ([found]) => found?.result,
    () => undefined,
  );
  if (!view) return { image: shot };
  const bitmap = await createImageBitmap(await (await fetch(shot)).blob());
  const ratio = bitmap.width / view.width; // screen pixels per CSS pixel, zoom included
  const area = view.crop ?? { left: 0, top: 0, right: view.width, bottom: bitmap.height / ratio };
  const scale = view.media ? ratio : Math.min(ratio, view.font ? Math.max(1, MIN_FONT_PX / view.font) : 1);
  const min_font = view.font ? view.font * scale : undefined;
  const width = Math.max(1, Math.round((area.right - area.left) * scale));
  const height = Math.max(1, Math.round((area.bottom - area.top) * scale));
  if (width === bitmap.width && height === bitmap.height) return { image: shot, min_font };
  const canvas = new OffscreenCanvas(width, height);
  const ctx = canvas.getContext("2d") as OffscreenCanvasRenderingContext2D;
  ctx.imageSmoothingQuality = "high";
  const [sx, sy] = [area.left * ratio, area.top * ratio];
  ctx.drawImage(bitmap, sx, sy, (area.right - area.left) * ratio, (area.bottom - area.top) * ratio, 0, 0, width, height);
  const png = new Uint8Array(await (await canvas.convertToBlob({ type: "image/png" })).arrayBuffer());
  return { image: `data:image/png;base64,${base64(png)}`, min_font };
}

async function capture(tabId: number, windowId: number): Promise<{ image: string; min_font?: number }> {
  return prepare(tabId, await chrome.tabs.captureVisibleTab(windowId, { format: "png" }));
}

async function toast(tabId: number, text: string, error: string, note = "", pending = false): Promise<void> {
  await chrome.scripting.executeScript({ target: { tabId }, func: showCopied, args: [text, error, note, pending] });
}

async function copyText(tab: chrome.tabs.Tab): Promise<void> {
  if (tab.id === undefined || !readable(tab.url)) {
    await badge("no", "this page is not read", tab.id);
    return;
  }
  // The text is copied and shown by a script in the page: without one the model's reading is lost.
  const scripted = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: () => true }).then(
    () => true,
    () => false,
  );
  if (!scripted) {
    await badge("no", "this page takes no script: its text cannot be copied", tab.id);
    return;
  }
  const shot = await capture(tab.id, tab.windowId);
  // After the capture, or the notice would be in the picture.
  await toast(tab.id, "", "", "Sufler is reading the text…", true);
  const id = crypto.randomUUID();
  const reply = new Promise<{ text?: string; error?: string }>((resolve) => {
    waiting.set(id, resolve);
    setTimeout(() => {
      if (waiting.delete(id)) resolve({ error: "no answer from the vision model within 60 s" });
    }, 60_000);
  });
  const failed = await send({ type: "read_image", id, url: tab.url, title: tab.title ?? "", ...shot }, tab.id);
  if (failed && waiting.delete(id)) {
    await toast(tab.id, "", failed);
    return;
  }
  const { text = "", error = "" } = await reply;
  await toast(tab.id, text, error);
}

// The bound tab's picture becomes part of the task; any other page's text is copied for you.
async function screenshot(tab: chrome.tabs.Tab): Promise<void> {
  const b = await bound();
  if (!b || tab.id !== b.tab) return copyText(tab);
  if (!tab.url || blocked(tab.url)) return;
  const shot = await capture(b.tab, tab.windowId);
  const failed = await send({ type: "screenshot", url: tab.url, title: tab.title ?? "", ...shot }, b.tab);
  const note = failed ? "" : "Sufler reads the picture into the task.";
  await toast(b.tab, "", failed, note);
}

chrome.action.onClicked.addListener((tab) => {
  // Asked before anything is awaited: the prompt needs the click's user gesture. With the site's
  // permission the tab stays bound when the page reloads; declined, a reload unbinds it.
  if (readable(tab.url)) {
    chrome.permissions.request({ origins: [site(tab.url)] }).catch(() => false);
  }
  void bind(tab);
});

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === "screenshot" && tab) void screenshot(tab);
});

// The reply says whether the task reached the hub, so the content script sends it again if not.
chrome.runtime.onMessage.addListener((msg, sender, reply) => {
  void bound().then(async (b) => {
    const url = sender.tab?.url ?? "";
    if (!b || sender.tab?.id !== b.tab || sender.id !== chrome.runtime.id || blocked(url) || msg?.type !== "task") {
      reply(false);
      return;
    }
    reply((await send({ ...msg, url, title: sender.tab?.title ?? "" }, b.tab)) === "");
  });
  return true;
});

// Leaving the site in the bound tab, or closing it, unbinds it. A page that only changes its
// address keeps its readers. A page of the same site that loads (a reload, or a link within it)
// loses them, and gets them again once loaded if you gave the site's permission at binding;
// without it the one-tab permission the click gave is gone, and the tab is unbound.
chrome.tabs.onUpdated.addListener((tabId, change) => {
  void bound().then(async (b) => {
    if (!b || tabId !== b.tab) return;
    const left = change.url !== undefined && (blocked(change.url) || new URL(change.url).origin !== b.origin);
    if (!left && change.status === undefined) return;
    if (!left && (await chrome.permissions.contains({ origins: [site(b.origin)] }))) {
      if (change.status !== "complete") return;
      // An error page or a permission taken back meanwhile refuses the readers: then unbind.
      const injected = await inject(tabId, b.nonce).then(
        () => true,
        () => false,
      );
      if (injected) return;
    }
    await unbind(tabId);
  });
});

chrome.tabs.onRemoved.addListener((tabId) => {
  void bound().then(async (b) => {
    if (b?.tab === tabId) await chrome.storage.session.remove("bound"); // its badge went with it
  });
});

// For the browser tests, which cannot click the toolbar button or press a browser shortcut.
Object.assign(globalThis, { suflerBind: bind, suflerScreenshot: screenshot });
