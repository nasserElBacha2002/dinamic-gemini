// @ts-check
const path = require("path");

/** @type {import('@playwright/test').PlaywrightTestConfig} */
module.exports = {
  testDir: path.join(__dirname),
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  reporter: [["list"]],
  use: {
    baseURL: "http://127.0.0.1:18765",
    ignoreHTTPSErrors: true,
    trace: "off",
    hasTouch: true,
  },
  webServer: {
    command: "bash tests/playwright/start-panel-server.sh",
    cwd: path.join(__dirname, "../.."),
    url: "http://127.0.0.1:18765/",
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
};