const {test, expect} = require("@playwright/test");

test.use({channel: "chrome", launchOptions: {chromiumSandbox: true}});

test("Chrome uses namespace and seccomp isolation", async ({page}) => {
  await page.goto("chrome://sandbox");
  const report = await page.locator("body").innerText();
  expect(report).toMatch(/PID namespaces\s+Yes/);
  expect(report).toMatch(/Network namespaces\s+Yes/);
  expect(report).toMatch(/Seccomp-BPF sandbox\s+Yes/);
});

test("Playwright delivers trusted input and isolates browser contexts", async ({browser, page}) => {
  const second = await browser.newPage();
  try {
    for (const tab of [page, second]) {
      await tab.route("**/*", route => route.fulfill({
        contentType: "text/html",
        body: `<button onclick="if(event.isTrusted){localStorage.setItem('clicked','yes');this.textContent='Done'}">Check</button>`,
      }));
      await tab.goto("https://guest.example.invalid/");
    }
    await page.getByRole("button", {name: "Check"}).click();
    await expect(page.getByRole("button")).toHaveText("Done");
    expect(await page.evaluate(() => localStorage.getItem("clicked"))).toBe("yes");
    expect(await second.evaluate(() => localStorage.getItem("clicked"))).toBeNull();
  } finally {
    await second.close();
  }
});
