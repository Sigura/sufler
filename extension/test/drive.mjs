// Drives the extension in Playwright's Chromium for tests/test_extension.py:
//   node extension/test/drive.mjs HUB_PORT
// Serves extension/test/pages and node_modules, loads a test copy of the extension that may reach
// 127.0.0.1 without a click (a test cannot click the toolbar button), and walks the scenarios.
// Prints one JSON line per step, then "done"; the Python test checks what reached the hub.
import { chromium } from "playwright";
import { cpSync, mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { execFileSync } from "node:child_process";
import { createServer } from "node:http";
import { createServer as createTlsServer } from "node:https";
import { tmpdir } from "node:os";
import { extname, join, normalize, resolve } from "node:path";

const root = resolve(import.meta.dirname, "../..");
const hubPort = Number(process.argv[2]);
if (!hubPort) throw new Error("usage: node extension/test/drive.mjs HUB_PORT");

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".txt": "text/plain", ".ttf": "font/ttf" };
function serve(req, res) {
  const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname));
  const base = path.startsWith("/pages/") ? join(root, "extension/test") : path.startsWith("/node_modules/") ? root : null;
  if (!base) return res.writeHead(404).end();
  try {
    const body = readFileSync(join(base, path));
    res.writeHead(200, { "Content-Type": TYPES[extname(path)] ?? "application/octet-stream" }).end(body);
  } catch {
    res.writeHead(404).end();
  }
}
const work = mkdtempSync(join(tmpdir(), "sufler-ext-"));
// A call app's host is HTTPS-only in Chromium (HSTS preload), so it gets a throwaway certificate.
execFileSync("openssl", ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=meet.google.com",
  "-keyout", join(work, "key.pem"), "-out", join(work, "cert.pem")], { stdio: "ignore" });
const server = createServer(serve);
const tls = createTlsServer({ key: readFileSync(join(work, "key.pem")), cert: readFileSync(join(work, "cert.pem")) }, serve);
await new Promise((r) => server.listen(0, "127.0.0.1", r));
await new Promise((r) => tls.listen(0, "127.0.0.1", r));
const port = server.address().port;

const ext = join(work, "extension");
cpSync(join(root, "extension"), ext, { recursive: true, filter: (p) => !p.includes("/test") });
const manifest = JSON.parse(readFileSync(join(ext, "manifest.json"), "utf8"));
manifest.host_permissions = ["<all_urls>"];
writeFileSync(join(ext, "manifest.json"), JSON.stringify(manifest));

const context = await chromium.launchPersistentContext(join(work, "profile"), {
  channel: "chromium",
  headless: true,
  viewport: { width: 1200, height: 900 },
  args: [
    `--disable-extensions-except=${ext}`,
    `--load-extension=${ext}`,
    // A call app's host, served here, so the test can check that it is never read (code-12).
    "--host-resolver-rules=MAP meet.google.com 127.0.0.1",
    "--ignore-certificate-errors",
    // A 200% screen: the screenshot is sent at one pixel per CSS pixel.
    "--force-device-scale-factor=2",
  ],
});
const worker = context.serviceWorkers()[0] ?? (await context.waitForEvent("serviceworker"));
await worker.evaluate((p) => chrome.storage.local.set({ port: p }), hubPort);

const say = (step, extra = {}) => console.log(JSON.stringify({ step, ...extra }));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function open(url) {
  const page = await context.newPage();
  await page.goto(url);
  await page.waitForFunction(() => window.ready === true);
  return page;
}

const bind = (url) =>
  worker.evaluate(async (u) => {
    const [tab] = await chrome.tabs.query({ url: u });
    await globalThis.suflerBind(tab);
    return (await chrome.action.getBadgeText({ tabId: tab.id })) || (await chrome.action.getBadgeText({}));
  }, url);

const shoot = (url) =>
  worker.evaluate(async (u) => {
    const [tab] = await chrome.tabs.query({ url: u });
    await globalThis.suflerScreenshot(tab);
  }, url);

const base = `http://127.0.0.1:${port}/pages`;

for (const name of ["monaco", "codemirror", "ace"]) {
  const url = `${base}/${name}.html`;
  const page = await open(url);
  say("bound", { url, badge: await bind(url) });
  await sleep(1500);
  // Another tab in front, without a new click. A real browser pauses the hidden tab's reads until
  // it shows again; Playwright keeps every tab visible, so here the edits arrive at once.
  const other = await context.newPage();
  await other.goto(`${base}/hidden.html?front`);
  await other.bringToFront();
  // Edit line 3 and select a word: the change and the selection are the signals.
  await page.evaluate((n) => {
    const ed = window.editor;
    if (n === "monaco") {
      ed.executeEdits("test", [{ range: new monaco.Range(3, 1, 3, 1), text: "# edited\n" }]);
      ed.setSelection(new monaco.Range(4, 5, 4, 11));
      ed.focus();
    } else if (n === "ace") {
      ed.session.insert({ row: 2, column: 0 }, "# edited\n");
      ed.selection.setRange({ start: { row: 3, column: 4 }, end: { row: 3, column: 10 } });
      ed.focus();
    } else {
      ed.dispatch({ changes: { from: ed.state.doc.line(3).from, insert: "# edited\n" } });
      const line = ed.state.doc.line(4);
      ed.dispatch({ selection: { anchor: line.from + 4, head: line.from + 10 } });
      ed.focus();
    }
  }, name);
  await sleep(2500);
  say("edited", { url });
  await other.close();
  if (name === "monaco") {
    await page.bringToFront();
    await shoot(url);
    await sleep(1500);
    say("screenshot", { url });
  }
  await page.close();
  await sleep(500);
}

{
  // A reload keeps the binding when the site's permission was given, as the test copy has it.
  const url = `${base}/ace.html?reload`;
  const page = await open(url);
  await bind(url);
  await sleep(1500);
  await page.reload();
  await page.waitForFunction(() => window.ready === true);
  await page.evaluate(() => window.editor.session.insert({ row: 0, column: 0 }, "# typed after reload\n"));
  await sleep(2500);
  say("reloaded", { url });
  await page.close();
}

{
  const url = `${base}/hidden.html`;
  const page = await open(url);
  await bind(url);
  await page.focus("#answer");
  await sleep(2500);
  say("hidden", { url });
  await page.close();
}

{
  // Bound again after an unbind: the page is read at once, though nothing on it changed.
  const url = `${base}/hidden.html?rebind`;
  const page = await open(url);
  await bind(url);
  await sleep(1500);
  await bind(url); // the same tab again unbinds it
  await sleep(500);
  // Unbound, the page is not read: a change sends the worker nothing.
  await worker.evaluate(() => {
    globalThis.suflerTasks = 0;
    chrome.runtime.onMessage.addListener((m) => {
      if (m?.type === "task") globalThis.suflerTasks += 1;
    });
  });
  await page.evaluate(() => document.body.append("Changed while unbound."));
  await sleep(1500);
  const unboundReads = await worker.evaluate(() => globalThis.suflerTasks);
  await bind(url);
  await sleep(1500);
  say("rebound", { url, unboundReads });
  await page.close();
}

{
  // The hotkey on a page that is not bound copies its text instead.
  const url = `${base}/hidden.html?copy`;
  const page = await open(url);
  await context.grantPermissions(["clipboard-read", "clipboard-write"], { origin: `http://127.0.0.1:${port}` });
  await page.bringToFront();
  // A selection: only it is read.
  await page.evaluate(() => getSelection().selectAllChildren(document.getElementById("statement")));
  await shoot(url);
  await sleep(1500);
  say("copied", { url, clip: await page.evaluate(() => navigator.clipboard.readText()) });
  // No selection, the mouse on a canvas: only the canvas is read, at the screen's pixels.
  await page.evaluate(() => {
    getSelection().removeAllRanges();
    const c = Object.assign(document.createElement("canvas"), { width: 300, height: 100 });
    c.style.cssText = "position:fixed;left:100px;top:300px;width:300px;height:100px";
    document.body.append(c);
  });
  await page.mouse.move(250, 350);
  await shoot(url);
  await sleep(1500);
  say("canvas", { url });
  await page.close();
}

{
  // Not bound: nothing from this tab may reach the hub (code-13).
  const url = `${base}/ace.html?unbound`;
  const page = await open(url);
  await page.evaluate(() => window.editor.session.insert({ row: 0, column: 0 }, "# typed while unbound\n"));
  await sleep(2000);
  say("unbound", { url });
  await page.close();
}

{
  const url = `https://meet.google.com:${tls.address().port}/pages/monaco.html`;
  const page = await open(url);
  say("call app", { url, badge: await bind(url) });
  await sleep(2000);
  await page.close();
}

await context.close();
server.close();
tls.close();
rmSync(work, { recursive: true, force: true });
console.log("done");
