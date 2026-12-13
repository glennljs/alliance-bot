import { chromium } from "playwright";
import { createHmac } from "node:crypto";
import { spawn } from "node:child_process";
import { createInterface } from "node:readline";
import { once } from "node:events";
import assert from "node:assert/strict";
import { setTimeout as pause } from "node:timers/promises";
const child = spawn(".venv/bin/python", ["tests/browser_server.py"], {
  cwd: "..",
  env: { ...process.env, PYTHONPATH: "." },
  stdio: ["ignore", "pipe", "inherit"],
});
let browser;
try {
  let base;
  for await (const line of createInterface({ input: child.stdout })) {
    if (line.startsWith("PORT ")) {
      base = "http://127.0.0.1:" + line.split(" ")[1];
      break;
    }
  }
  assert(base);
  for (let i = 0; i < 60; i++) {
    if (await fetch(base + "/healthz").catch(() => null)) break;
    await pause(100);
  }
  browser = await chromium.launch();
  for (const width of [390, 768, 1024, 1440]) {
    const page = await browser.newPage({
      viewport: { width, height: 844 },
      hasTouch: width < 800,
    });
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const fields = {
      auth_date: String(Math.floor(Date.now() / 1000)),
      user: JSON.stringify({ id: 11, first_name: "Test" }),
    };
    const secret = createHmac("sha256", "WebAppData")
      .update("123456:offline")
      .digest();
    const hash = createHmac("sha256", secret)
      .update(
        Object.entries(fields)
          .map(([k, v]) => k + "=" + v)
          .join("\n"),
      )
      .digest("hex");
    const initData = new URLSearchParams({ ...fields, hash }).toString();
    await page.route("https://telegram.org/**", (r) =>
      r.fulfill({
        contentType: "application/javascript",
        body: `window.Telegram={WebApp:{initData:${JSON.stringify(initData)},colorScheme:"${width === 768 ? "dark" : "light"}",expand(){},ready(){},onEvent(){},BackButton:{show(){},hide(){},onClick(){},offClick(){}}}}`,
      }),
    );
    await page.goto(base + "/app/");
    await page.locator(".gridwrap").waitFor();
    assert(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    const grid = page.locator(".gridwrap");
    const corner = page.locator("thead th").first();
    const before = await corner.boundingBox();
    await grid.evaluate((el) => el.scrollTo(300, 500));
    await pause(100);
    const after = await corner.boundingBox();
    assert(
      Math.abs(before.x - after.x) < 2 && Math.abs(before.y - after.y) < 2,
    );
    await grid.evaluate((el) => el.scrollTo(0, 0));
    await page.getByLabel("Filter group").selectOption("1");
    assert(await corner.innerText().then((s) => s.includes("16")));
    await page.getByLabel("Filter group").selectOption("0");
    await page.locator(".mine button").first().click();
    await page.getByRole("button", { name: "0.5", exact: true }).click();
    await page.locator("textarea").fill("Synthetic " + width);
    await page.getByText("Save RSVP").click();
    await page
      .locator(".mine")
      .getByText("Synthetic " + width)
      .waitFor();
    assert.equal(
      await page.locator(".totals strong").first().textContent(),
      "31",
    );
    await page.locator(".date").first().click();
    await page.getByRole("dialog").getByText("Attending · 49").waitFor();
    await page.getByLabel("Close", { exact: true }).click();
    await page.getByRole("button", { name: "Sessions", exact: true }).click();
    await page.reload();
    await page.getByRole("heading", { name: "Sessions" }).waitFor();
    await page.getByRole("button", { name: "Matrix", exact: true }).click();
    assert.deepEqual(errors, []);
    await page.close();
  }
} finally {
  await browser?.close();
  if (child.exitCode === null) {
    const exited = once(child, "exit");
    child.kill();
    await exited;
  }
}
