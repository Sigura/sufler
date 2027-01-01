// Renders each HTML file here to a PDF beside it, with Playwright's Chromium: node make.mjs
import { readdirSync } from "node:fs";
import { chromium } from "playwright";

const here = new URL(".", import.meta.url).pathname;
const browser = await chromium.launch({ channel: "chromium" });
const page = await browser.newPage();
for (const name of readdirSync(here).filter((n) => n.endsWith(".html"))) {
  await page.goto(`file://${here}${name}`);
  await page.pdf({ path: `${here}${name.replace(/\.html$/, ".pdf")}`, format: "A4" });
}
await browser.close();
