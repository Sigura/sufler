// What every part of the page shares: the DOM helpers, the socket to the hub and whether a
// call runs.

export interface Message {
  type: string;
  t?: string;
  [key: string]: unknown;
}

export function el<T extends HTMLElement>(id: string): T {
  const found = document.getElementById(id);
  if (!found) throw new Error(`no #${id} in the page`);
  return found as T;
}

export function node(tag: string, className: string, text = ""): HTMLElement {
  const made = document.createElement(tag);
  made.className = className;
  made.textContent = text;
  return made;
}

// Only the parts whose content changed are replaced: the extension reports after each typing
// pause and a solution streams in, and rebuilding the rest would drop your selection in it.
export interface Part { key: string; sig: string; make: () => HTMLElement }

export function patch(box: HTMLElement, parts: Part[]): void {
  const old = new Map([...box.children].map((c) => [(c as HTMLElement).dataset.part, c as HTMLElement]));
  let prev: HTMLElement | null = null;
  for (const p of parts) {
    let n = old.get(p.key);
    old.delete(p.key);
    if (!n || n.dataset.sig !== p.sig) {
      const fresh = p.make();
      fresh.dataset.part = p.key;
      fresh.dataset.sig = p.sig;
      if (n) n.replaceWith(fresh);
      else if (prev) prev.after(fresh);
      else box.prepend(fresh);
      n = fresh;
    }
    prev = n;
  }
  for (const n of old.values()) n.remove();
}

// Moving the same tiles back into place would still drop a selection or focus inside them.
export function place(into: HTMLElement, boxes: HTMLElement[]): void {
  const now = into.children;
  if (boxes.length !== now.length || boxes.some((b, i) => b !== now[i])) into.replaceChildren(...boxes);
}

// The header wraps on a narrow window: a panel that opens below it starts at its bottom.
export function underHeader(): string {
  return `${document.querySelector("header")?.getBoundingClientRect().bottom ?? 52}px`;
}

let socket: WebSocket | null = null;

export function setSocket(ws: WebSocket): void {
  socket = ws;
}

export function send(message: object): void {
  if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(message));
}

export let inMeeting = false;

export function setInMeeting(on: boolean): void {
  inMeeting = on;
}
