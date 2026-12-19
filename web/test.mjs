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
    const ownHeader = grid.locator(".mine th");
    assert.match(await ownHeader.innerText(), /^Test\s+Your RSVP$/);
    const corner = page.locator("thead th").first();
    const before = await corner.boundingBox();
    await grid.evaluate((el) => el.scrollTo(300, 500));
    await pause(100);
    const after = await corner.boundingBox();
    assert(
      Math.abs(before.x - after.x) < 2 && Math.abs(before.y - after.y) < 2,
    );
    await grid.evaluate((el) => el.scrollTo(0, 0));
    await page.getByLabel("Next month").click();
    assert.equal(await page.getByLabel("Roster status").inputValue(), "0");
    await page.getByLabel("Roster status").selectOption("1");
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
    const report = page
      .locator("dialog details")
      .filter({ hasText: "Last-minute changes · 1 player" });
    await report.getByText("45 min before", { exact: false }).waitFor();
    assert.deepEqual(await report.locator(".status").allTextContents(), [
      "Unanswered",
      "0.5",
    ]);
    await page.getByLabel("Close", { exact: true }).click();
    await page.getByRole("button", { name: "Events", exact: true }).click();
    await page.reload();
    await page.getByRole("heading", { name: "Events" }).waitFor();
    await page.getByText("Last-minute changes · 1 player").waitFor();
    await page.getByRole("button", { name: "Matrix", exact: true }).click();
    if (width === 1440) {
      await page.getByLabel("Next month").click();
      // Hold the invitation request while the admin switches to a different event.
      const gate = Promise.withResolvers();
      await page.route(
        "**/api/actions",
        async (route) => {
          await gate.promise;
          await route.continue();
        },
        { times: 1 },
      );
      const openInvites = async (index) => {
        await page.locator(".date").nth(index).click();
        await page.getByText("Guest invitations").click();
      };
      const close = () => page.getByLabel("Close", { exact: true }).click();
      await openInvites(0);
      await page.getByText("Create single-use code").click();
      await close();
      await openInvites(1);
      gate.resolve();
      await page.locator("dialog fieldset:enabled").waitFor();
      assert.equal(await page.locator("dialog code").count(), 0);
      await close();
      await openInvites(0);
      await page.locator("dialog code").waitFor();
      assert.equal(
        await page
          .locator("dialog details")
          .filter({ hasText: "Guest invitations" })
          .locator(".line")
          .count(),
        1,
      );
      await close();

      // A refresh after another admin deletes the current filter must show all groups.
      await page.getByLabel("Filter group").selectOption("1");
      await page.route("**/api/state", async (route) => {
        const response = await route.fetch();
        const data = await response.json();
        data.groups = data.groups.filter((g) => g.id !== 1);
        for (const p of data.players)
          p.groups = p.groups.filter((id) => id !== 1);
        await route.fulfill({ response, json: data });
      });
      await page.locator(".mine button").first().click();
      await page.getByText("Save RSVP").click();
      await page.locator("dialog").waitFor({ state: "hidden" });
      assert.equal(await page.getByLabel("Filter group").inputValue(), "0");
      assert.equal(
        await page.locator(".totals strong").first().textContent(),
        "49",
      );
    }
    if (width === 1440) {
      await page.getByText("New event").click();
      await page.getByLabel("Event type").selectOption("Tournament");
      await page.getByLabel("Title").fill("Autumn Cup");
      await page.getByLabel("Start ·").fill("2040-10-20T19:30");
      await page.getByLabel("End ·").fill("2040-10-21T00:00");
      await page.getByLabel("Location").fill("North Field");
      const description = "Bring shoes.\nMeet by the gate.";
      await page.getByLabel("Description (optional)").fill(description);
      await page.getByText("Save event").click();
      await page.locator("dialog").waitFor({ state: "hidden" });
      await page.getByRole("button", { name: "Events", exact: true }).click();
      await page.getByText("Autumn Cup").click();
      const dialog = page.getByRole("dialog");
      await dialog.getByText("Tournament").waitFor();
      await dialog
        .getByText(/Saturday 20 Oct 7:30pm – Sunday 21 Oct 12am/)
        .waitFor();
      assert.equal(
        await dialog.getByText("Bring shoes. Meet by the gate.").innerText(),
        description,
      );
      await page.getByLabel("Close", { exact: true }).click();
      await page.getByRole("button", { name: "Roster", exact: true }).click();
      const owner = page.getByRole("button", {
        name: /\bTest\s+admin.*active$/,
      });
      await owner.click();
      const gender = dialog.getByLabel("Gender");
      assert.deepEqual(await gender.locator("option").allTextContents(), [
        "Unspecified (current)",
        "Male",
        "Female",
      ]);
      await gender.selectOption("Female");
      await dialog.getByLabel("Aliases").fill("Captain\nT");
      await dialog.getByRole("button", { name: "Save player" }).click();
      await dialog.waitFor({ state: "hidden" });
      await owner.click();
      assert.equal(await gender.inputValue(), "Female");
      assert.equal(
        await dialog.getByLabel("Aliases").inputValue(),
        "Captain\nT",
      );
    }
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
