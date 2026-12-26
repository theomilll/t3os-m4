const assert = require("node:assert/strict");
const { chromium } = require("@playwright/test");

async function check(port) {
  assert.match(port, /^\d+$/);
  const origin = "http://127.0.0.1:" + port;
  const browser = await chromium.launch({ channel: "chrome", chromiumSandbox: true });
  try {
    const page = await browser.newPage({ serviceWorkers: "block" });
    await page.route("**/*", route =>
      new URL(route.request().url()).origin === origin ? route.continue() : route.abort()
    );
    await page.goto(origin, { timeout: 10000 });
    await page.getByRole("heading", { name: "Pair with this environment" }).waitFor({ timeout: 8000 });
    assert.equal(await page.getByRole("textbox", { name: "Pairing token" }).count(), 1);
    assert.ok(!(await page.locator("body").innerText()).includes("guest-check-project"));
  } finally {
    await browser.close();
  }
}

check(process.argv[2]).catch(() => {
  console.error("The guest web client did not show the expected pairing screen.");
  process.exitCode = 1;
});
