// @ts-check
const { test, expect } = require("@playwright/test");
const fs = require("fs");
const path = require("path");

const VIEWPORTS = [
  { width: 768, height: 1024, name: "768x1024" },
  { width: 1024, height: 768, name: "1024x768" },
  { width: 820, height: 1180, name: "820x1180" },
  { width: 1180, height: 820, name: "1180x820" },
  { width: 800, height: 1280, name: "800x1280" },
  { width: 1280, height: 800, name: "1280x800" },
  { width: 390, height: 844, name: "390x844" },
  { width: 1440, height: 900, name: "1440x900" },
];

const SCREENSHOT_DIR = path.join(__dirname, "screenshots");
const HOME_TOUCH_SELECTORS = [
  ".nav button[data-nav]",
  "#capture-start",
  "#capture-finish",
];

async function assertNoHorizontalScroll(page) {
  const metrics = await page.evaluate(() => {
    const doc = document.documentElement;
    return {
      scrollWidth: doc.scrollWidth,
      clientWidth: doc.clientWidth,
      bodyScrollWidth: document.body.scrollWidth,
    };
  });
  expect(metrics.scrollWidth).toBeLessThanOrEqual(metrics.clientWidth + 1);
  expect(metrics.bodyScrollWidth).toBeLessThanOrEqual(metrics.clientWidth + 1);
}

async function assertMinTouchTargets(page, selectors, minPx = 44) {
  const sizes = await page.evaluate((selectors) => {
    /** @type {Record<string, {w:number,h:number}>} */
    const out = {};
    for (const sel of selectors) {
      const nodes = document.querySelectorAll(sel);
      if (!nodes.length) continue;
      const el = nodes[0];
      const r = el.getBoundingClientRect();
      if (r.width <= 0 && r.height <= 0) continue;
      out[sel] = { w: r.width, h: r.height };
    }
    return out;
  }, selectors);
  for (const [sel, box] of Object.entries(sizes)) {
    expect(box.h, `${sel} height`).toBeGreaterThanOrEqual(minPx - 0.5);
    expect(Math.min(box.w, box.h), `${sel} touch box`).toBeGreaterThanOrEqual(minPx - 0.5);
  }
}

test.beforeAll(() => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
});

for (const vp of VIEWPORTS) {
  test(`panel layout ${vp.name}`, async ({ page }) => {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.waitForSelector("nav.nav", { state: "visible" });
    await assertNoHorizontalScroll(page);
    await assertMinTouchTargets(page, HOME_TOUCH_SELECTORS);
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, `home-${vp.name}.png`),
      fullPage: true,
    });
  });
}

test("tablet screens: RAW, gallery, settings, diagnostics", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const screens = ["raw", "photos", "history", "diagnostics", "settings"];
  for (const screen of screens) {
    await page.locator(`.nav button[data-nav="${screen}"]`).click();
    await page.waitForSelector(`#${screen}.page.active`);
    await assertNoHorizontalScroll(page);
    const screenSelectors = {
      raw: ["#raw-export", "#raw-prev", "#search"],
      photos: ["#gallery-prev", "#gallery-filter"],
      history: [],
      diagnostics: ["#refresh-diag"],
      settings: ["#catalog-sync-now", "#theme"],
    };
    const selectors = screenSelectors[screen] || [];
    if (selectors.length) await assertMinTouchTargets(page, selectors);
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, `nav-${screen}-1024x768.png`),
      fullPage: true,
    });
  }
});

test("orientation class toggles on resize", async ({ page }) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("html")).toHaveClass(/orientation-portrait/);
  await page.setViewportSize({ width: 1180, height: 820 });
  await expect(page.locator("html")).toHaveClass(/orientation-landscape/);
  await assertNoHorizontalScroll(page);
});