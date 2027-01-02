// What a tile holds beyond its first lines: the line to say aloud, and level 2, the details a
// sub agent writes when you gather the tile, with a diagram drawn by mermaid. Each function
// takes the tile's node from the page.

import { node, send } from "./common.js";
import type { Message } from "./common.js";

interface Details { explain: string; example: string; sources: { path: string; title: string }[]; diagram?: string }

// The details grow in place inside the tile: nothing else in the frame moves.
// The card's line in the language the others speak, to say aloud, above your own line.
export function showCardLine(box: HTMLElement | undefined, m: Message): void {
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

export function showDetails(box: HTMLElement | undefined, m: Message): void {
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
export function streamDetails(box: HTMLElement | undefined, m: Message): void {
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
export function writingPart(box: HTMLElement): HTMLElement {
  let part = box.querySelector<HTMLElement>(".details.streaming");
  if (!part) {
    box.querySelector(".details.failed")?.remove();
    part = node("div", "details streaming");
    part.append(node("p", "explain", ""));
    box.append(part);
  }
  return part;
}
