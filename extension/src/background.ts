// The extension's service worker: binds one tab, injects the readers into it, and forwards what
// they read to the local hub. Nothing is read from a tab you did not bind (code-13), and nothing
// from a call app (code-12).

const BLOCKED_HOSTS = ["meet.google.com", "teams.microsoft.com", "teams.live.com", "zoom.us"];
const DEFAULT_PORT = 8765;

interface Bound {
  tab: number;
  origin: string;
  nonce: string;
}

let socket: WebSocket | null = null;
let call = false;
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

async function bound(): Promise<Bound | null> {
  const { bound } = await chrome.storage.session.get("bound");
  return (bound as Bound | undefined) ?? null;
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
    call = msg.call === true;
    void bound().then((b) => {
      if (b) void badge(call ? "on" : "idle", call ? "reading this tab for the call" : `bound; ${msg.why ?? "no call running"}`, b.tab);
    });
  };
  ws.onclose = () => {
    if (socket === ws) socket = null;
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
  type Found = { editor: string; code: string; language: string; cursor_line: number; selection: string };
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

async function bind(tab: chrome.tabs.Tab): Promise<void> {
  const current = await bound();
  if (tab.id === undefined || !tab.url) return;
  if (current?.tab === tab.id) {
    await chrome.storage.session.remove("bound");
    await badge("", "bind this tab", tab.id);
    return;
  }
  if (blocked(tab.url) || !tab.url.startsWith("http")) {
    await badge("no", "this page is not read", tab.id);
    return;
  }
  // Only one tab is bound: the one bound before loses its badge.
  if (current) await badge("", "bind this tab", current.tab);
  const nonce = crypto.randomUUID();
  const b: Bound = { tab: tab.id, origin: new URL(tab.url).origin, nonce };
  await chrome.storage.session.set({ bound: b });
  const target = { tabId: tab.id };
  await chrome.scripting.executeScript({ target, world: "MAIN", func: pageReader, args: [nonce] });
  await chrome.scripting.executeScript({
    target,
    func: (n: string) => {
      (globalThis as any).suflerNonce = n;
    },
    args: [nonce],
  });
  await chrome.scripting.executeScript({ target, files: ["dist/content.js"] });
  await badge("…", "bound; connecting to the Sufler hub", tab.id);
  await connect().catch((e: Error) => badge("off", e.message, tab.id));
}

// Shown inside the page, in a closed shadow root so the page's styles don't touch it; the text is
// copied while the page still has the focus the hotkey left it.
function showCopied(text: string, error: string, note = ""): void {
  const host = document.createElement("div");
  const root = host.attachShadow({ mode: "closed" });
  const box = document.createElement("div");
  box.style.cssText =
    "position:fixed;right:16px;bottom:16px;z-index:2147483647;max-width:420px;padding:10px 14px;" +
    "background:#1f2937;color:#f9fafb;font:13px/1.4 sans-serif;border-radius:8px;white-space:pre-wrap;" +
    "max-height:40vh;overflow:auto;box-shadow:0 4px 16px rgba(0,0,0,.3)";
  root.append(box);
  document.documentElement.append(host);
  const done = (note: string) => {
    box.textContent = note;
    setTimeout(() => host.remove(), 5000);
  };
  if (error) return done(`Sufler: ${error}`);
  if (note) return done(note);
  navigator.clipboard.writeText(text).then(
    () => done(`Sufler copied the text:\n${text.slice(0, 600)}`),
    () => done(`Sufler read the text, but could not copy it:\n${text.slice(0, 600)}`),
  );
}

async function copyText(tab: chrome.tabs.Tab): Promise<void> {
  if (tab.id === undefined || !tab.url?.startsWith("http") || blocked(tab.url)) {
    await badge("no", "this page is not read", tab.id);
    return;
  }
  const image = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
  const id = crypto.randomUUID();
  const reply = new Promise<{ text?: string; error?: string }>((resolve) => {
    waiting.set(id, resolve);
    setTimeout(() => {
      if (waiting.delete(id)) resolve({ error: "no answer from the vision model within 60 s" });
    }, 60_000);
  });
  const failed = await send({ type: "read_image", id, url: tab.url, title: tab.title ?? "", image }, tab.id);
  if (failed && waiting.delete(id)) {
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: showCopied, args: ["", failed] });
    return;
  }
  const { text = "", error = "" } = await reply;
  await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: showCopied, args: [text, error] });
}

// The bound tab's picture becomes part of the task; any other page's text is copied for you.
async function screenshot(tab: chrome.tabs.Tab): Promise<void> {
  const b = await bound();
  if (!b || tab.id !== b.tab) return copyText(tab);
  if (!tab.url || blocked(tab.url)) return;
  const image = await chrome.tabs.captureVisibleTab(tab.windowId, { format: "png" });
  const failed = await send({ type: "screenshot", url: tab.url, title: tab.title ?? "", image }, b.tab);
  const note = failed ? "" : "Sufler reads the picture into the task.";
  await chrome.scripting.executeScript({ target: { tabId: b.tab }, func: showCopied, args: ["", failed, note] });
}

chrome.action.onClicked.addListener((tab) => void bind(tab));

chrome.commands.onCommand.addListener((command, tab) => {
  if (command === "screenshot" && tab) void screenshot(tab);
});

chrome.runtime.onMessage.addListener((msg, sender) => {
  void bound().then((b) => {
    const url = sender.tab?.url ?? "";
    if (!b || sender.tab?.id !== b.tab || sender.id !== chrome.runtime.id || blocked(url)) return;
    if (msg?.type === "task") void send({ ...msg, url, title: sender.tab?.title ?? "" }, b.tab);
  });
});

// Loading another page in the bound tab, or closing it, unbinds it: the readers die with the
// page, and so does the one-tab permission the click gave. A page that only changes its address
// keeps its readers, unless it leaves the site.
chrome.tabs.onUpdated.addListener((tabId, change) => {
  void bound().then(async (b) => {
    if (!b || tabId !== b.tab) return;
    const left = change.url !== undefined && (blocked(change.url) || new URL(change.url).origin !== b.origin);
    if (change.status === "loading" || left) {
      await chrome.storage.session.remove("bound");
      await badge("", "bind this tab", tabId);
    }
  });
});

chrome.tabs.onRemoved.addListener((tabId) => {
  void bound().then(async (b) => {
    if (b?.tab === tabId) await chrome.storage.session.remove("bound"); // its badge went with it
  });
});

// For the browser tests, which cannot click the toolbar button or press a browser shortcut.
Object.assign(globalThis, { suflerBind: bind, suflerScreenshot: screenshot });
