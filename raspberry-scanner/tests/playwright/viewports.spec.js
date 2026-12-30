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
  "#capture-download",
];
const NAV_SCREENS = ["home", "raw", "photos", "history", "diagnostics", "settings"];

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

/**
 * Each selector must match at least one visible control meeting min touch size.
 * Skipping missing or zero-size nodes would hide layout regressions.
 */
/** @param {import('@playwright/test').Page} page */
async function stubPanelState(page, capture, scanning = false) {
  const payload = { capture, scanning };
  await page.route("**/api/state", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify(payload),
    });
  });
  await page.route("**/api/panel/home", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        counters: { physical_count: capture.physical_count || 0 },
        context: capture.state === "ACTIVE" ? { started_at: "2026-01-01T12:00:00Z" } : null,
        connectivity: { backend_configured: false },
      }),
    });
  });
}

async function assertVisibleTouchTargets(page, selectors, minPx = 44) {
  const problems = await page.evaluate(
    ({ selectors, minPx }) => {
      /** @type {string[]} */
      const out = [];
      for (const sel of selectors) {
        const nodes = Array.from(document.querySelectorAll(sel));
        const visible = nodes.filter((el) => {
          if (el.hidden) return false;
          const st = getComputedStyle(el);
          if (st.display === "none" || st.visibility === "hidden") return false;
          const r = el.getBoundingClientRect();
          return r.width > 0.5 && r.height > 0.5;
        });
        if (!visible.length) {
          out.push(`${sel}: no visible element`);
          continue;
        }
        for (const el of visible) {
          const r = el.getBoundingClientRect();
          if (r.height < minPx - 0.5 || Math.min(r.width, r.height) < minPx - 0.5) {
            out.push(`${sel}: ${Math.round(r.width)}×${Math.round(r.height)}px`);
          }
        }
      }
      return out;
    },
    { selectors, minPx }
  );
  expect(problems, "touch targets").toEqual([]);
}

test.beforeAll(() => {
  fs.mkdirSync(SCREENSHOT_DIR, { recursive: true });
});

for (const vp of VIEWPORTS) {
  test(`panel layout ${vp.name}`, async ({ page }) => {
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto("/", { waitUntil: "domcontentloaded" });
    await page.waitForSelector("nav.nav", { state: "visible" });
    await expect(page.locator("html")).toHaveClass(/touch/);
    await assertNoHorizontalScroll(page);
    await assertVisibleTouchTargets(page, HOME_TOUCH_SELECTORS);
    await page.screenshot({
      path: path.join(SCREENSHOT_DIR, `home-${vp.name}.png`),
      fullPage: true,
    });
  });
}

test("tablet screens: RAW, gallery, settings, diagnostics", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const screenSelectors = {
    raw: ["#raw-export", "#raw-prev", "#raw-next", "#search"],
    photos: ["#gallery-prev", "#gallery-next", "#gallery-filter"],
    history: [],
    diagnostics: ["#refresh-diag"],
    settings: ["#catalog-sync-now", "#theme"],
  };
  for (const screen of ["raw", "photos", "history", "diagnostics", "settings"]) {
    await page.locator(`.nav button[data-nav="${screen}"]`).click();
    await page.waitForSelector(`#${screen}.page.active`);
    await assertNoHorizontalScroll(page);
    const selectors = screenSelectors[screen] || [];
    if (selectors.length) await assertVisibleTouchTargets(page, selectors);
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
  await page.waitForTimeout(160);
  await expect(page.locator("html")).toHaveClass(/orientation-landscape/);
  await assertNoHorizontalScroll(page);
});

test("nav round-trip activates expected pages", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#home.page")).toHaveClass(/active/);
  for (const screen of NAV_SCREENS) {
    await page.locator(`.nav button[data-nav="${screen}"]`).click();
    await expect(page.locator(`.nav button[data-nav="${screen}"]`)).toHaveClass(/active/);
    await expect(page.locator(`#${screen}.page`)).toHaveClass(/active/);
    await assertNoHorizontalScroll(page);
  }
});

test("capture start without aisle shows validation toast", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await page.route("**/api/state", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "IDLE" }, scanning: false }),
    });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    const aisle = document.getElementById("aisle");
    if (aisle) aisle.value = "";
  });
  await page.locator("#capture-start").scrollIntoViewIfNeeded();
  await page.locator("#capture-start").click();
  await expect(page.locator("#toast")).toHaveClass(/show/, { timeout: 5000 });
  await expect(page.locator("#toast")).toContainText(/pasillo/i);
});

test("poll does not re-enable capture-start during slow start request", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.goto("/", { waitUntil: "networkidle" });
  /** @type {() => void} */
  let releaseStart;
  const startGate = new Promise((resolve) => {
    releaseStart = () => resolve(undefined);
  });
  await page.route("**/api/capture/start", async (route) => {
    await startGate;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "ACTIVE" } }),
    });
  });
  await page.evaluate(() => {
    const aisle = document.getElementById("aisle");
    if (aisle) aisle.value = "P01";
  });
  await page.locator("#capture-start").scrollIntoViewIfNeeded();
  const clickPromise = page.locator("#capture-start").click();
  await expect(page.locator("#capture-start")).toBeDisabled({ timeout: 3000 });
  await page.waitForTimeout(1200);
  await expect(page.locator("#capture-start")).toBeDisabled();
  const startResponse = page.waitForResponse(
    (resp) => resp.url().includes("/api/capture/start") && resp.request().method() === "POST"
  );
  releaseStart();
  await clickPromise;
  await startResponse;
});

test("double tap capture start sends one POST", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  let starts = 0;
  await page.route("**/api/capture/start", async (route) => {
    starts += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "ACTIVE" } }),
    });
  });
  await stubPanelState(page, { state: "IDLE" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.evaluate(() => {
    const aisle = document.getElementById("aisle");
    if (aisle) aisle.value = "P01";
  });
  const btn = page.locator("#capture-start");
  await btn.scrollIntoViewIfNeeded();
  await btn.click({ clickCount: 2, delay: 40 });
  await page.waitForTimeout(900);
  expect(starts).toBe(1);
});

test("finish dialog cancel keeps finish available", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 1024 });
  await stubPanelState(page, { state: "ACTIVE", aisle_code: "P01" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const finish = page.locator("#capture-finish");
  await finish.scrollIntoViewIfNeeded();
  await expect(finish).toBeEnabled({ timeout: 5000 });
  await finish.click();
  await expect(page.locator("#dialog")).toBeVisible();
  await page.locator("#cancel-finish").click();
  await expect(page.locator("#dialog")).toBeHidden();
  await expect(finish).toBeEnabled();
});

test("finish confirm posts and shows toast", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.route("**/api/capture/finish", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "FINISHED", package_filename: "pkg.zip" } }),
    });
  });
  await stubPanelState(page, { state: "ACTIVE" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.locator("#capture-finish").click();
  await page.locator("#confirm-finish").click();
  await expect(page.locator("#toast")).toContainText(/finalizada/i, { timeout: 5000 });
});

test("export retry posts after export failed state", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  let exports = 0;
  await page.route("**/api/capture/export", async (route) => {
    exports += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "FINISHED", package_filename: "ok.zip" } }),
    });
  });
  await stubPanelState(page, { state: "EXPORT_FAILED" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const retry = page.locator("#capture-export-retry");
  await expect(retry).toBeVisible();
  await retry.click();
  await expect(page.locator("#toast")).toContainText(/reintentada/i, { timeout: 5000 });
  expect(exports).toBe(1);
});

test("upload retry posts when upload failed", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  let uploads = 0;
  await page.route("**/api/capture/upload", async (route) => {
    uploads += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "FINISHED", upload_state: "OK" } }),
    });
  });
  await stubPanelState(page, {
    state: "FINISHED",
    package_filename: "pkg.zip",
    upload_state: "UPLOAD_FAIL",
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  const retry = page.locator("#capture-upload-retry");
  await expect(retry).toBeVisible();
  await retry.click();
  await expect(page.locator("#toast")).toContainText(/reintentado/i, { timeout: 5000 });
  expect(uploads).toBe(1);
});

test("capture download requests zip when package ready", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  let downloadHits = 0;
  await page.route("**/api/capture/download**", async (route) => {
    downloadHits += 1;
    await route.fulfill({
      status: 200,
      contentType: "application/zip",
      body: Buffer.from("PK\x03\x04"),
      headers: { "Content-Disposition": 'attachment; filename="capture-package.zip"' },
    });
  });
  await stubPanelState(page, { state: "FINISHED", package_filename: "capture-package.zip" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.locator("#capture-download").click();
  await page.waitForTimeout(800);
  expect(downloadHits).toBe(1);
});

test("photos gallery renders mocked tiles", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.route("**/api/panel/photos?**", async (route) => {
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        total: 1,
        items: [
          {
            sequence: 7,
            event_id: "evt-7",
            photo_state: "Completa",
            captured_at: "2026-01-01T12:00:01Z",
          },
        ],
      }),
    });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.locator('.nav button[data-nav="photos"]').click();
  await expect(page.locator("#photos.page.active")).toBeVisible();
  await expect(page.locator("#gallery .panel.tile")).toHaveCount(1);
  await assertNoHorizontalScroll(page);
});

test("raw list paginates with mocked events", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  await page.route("**/api/panel/raw-events?**", async (route) => {
    const url = new URL(route.request().url());
    const offset = Number(url.searchParams.get("offset") || "0");
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        total: 30,
        total_raw: 30,
        items:
          offset === 0
            ? [{ sequence: 1, event_id: "e1", classification: "Reconocida", photo_state: "Completa" }]
            : [{ sequence: 19, event_id: "e19", classification: "Pendiente", photo_state: "Pendiente" }],
      }),
    });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await page.locator('.nav button[data-nav="raw"]').click();
  await expect(page.locator("#raw-body tr[data-event]")).toHaveCount(1);
  await page.locator("#raw-next").click();
  await expect(page.locator("#raw-page")).toContainText("Página 2");
});

test("rotation during active capture keeps controls usable", async ({ page }) => {
  await page.setViewportSize({ width: 820, height: 1180 });
  await stubPanelState(page, { state: "ACTIVE", aisle_code: "P01" });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#capture-finish")).toBeEnabled();
  await page.setViewportSize({ width: 1180, height: 820 });
  await page.waitForTimeout(200);
  await expect(page.locator("html")).toHaveClass(/orientation-landscape/);
  await assertNoHorizontalScroll(page);
  await expect(page.locator("#capture-finish")).toBeEnabled();
});

test("poll error recovery updates last-sync label", async ({ page }) => {
  await page.setViewportSize({ width: 1024, height: 768 });
  let pollFail = true;
  await page.route("**/api/panel/home", async (route) => {
    if (pollFail) {
      await route.fulfill({ status: 503, contentType: "application/json", body: "{}" });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ counters: {}, connectivity: {} }),
    });
  });
  await page.route("**/api/state", async (route) => {
    if (pollFail) {
      await route.fulfill({ status: 503, contentType: "application/json", body: "{}" });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ capture: { state: "IDLE" }, scanning: false }),
    });
  });
  await page.goto("/", { waitUntil: "domcontentloaded" });
  await expect(page.locator("#last-sync")).toContainText(/sin conexión/i, { timeout: 8000 });
  pollFail = false;
  await page.waitForTimeout(3500);
  await expect(page.locator("#last-sync")).toContainText(/actualizado/i, { timeout: 8000 });
});