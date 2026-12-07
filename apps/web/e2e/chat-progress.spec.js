import { test, expect, prepareReview, imageFile } from "./fixtures.js";

test("blinking dots show once the tutor has the message, until its reply starts", async ({ page, app }) => {
  // Stand in for the tutor stream: send job_started, then hold the reply until the test says so.
  await page.addInitScript(() => {
    const realFetch = window.fetch;
    window.fetch = (input, init) => {
      const url = typeof input === "string" ? input : input.url;
      if (!url.endsWith("/tutor-stream")) return realFetch(input, init);
      const encoder = new TextEncoder();
      const frame = (event) => encoder.encode(`data: ${JSON.stringify(event)}\n\n`);
      const body = new ReadableStream({
        async start(controller) {
          controller.enqueue(frame({ type: "job_started", job_id: "job" }));
          await new Promise((resolve) => {
            window.__releaseTutorReply = resolve;
          });
          controller.enqueue(frame({ type: "text_delta", text: "Here is my reply" }));
          await new Promise((resolve) => {
            window.__finishTutorReply = resolve;
          });
          controller.enqueue(frame({ type: "message_completed", text: "Here is my reply" }));
          controller.close();
        },
      });
      return Promise.resolve(new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } }));
    };
  });
  await page.reload();
  await prepareReview(page, app, 1);

  await page.locator('[data-testid="tutor-message-input"]').fill("Is this right?");
  await page.locator('[data-testid="tutor-send-button"]').click();
  const dots = page.locator('[data-testid="tutor-thinking"]');
  await expect(dots).toBeVisible();

  await page.waitForFunction(() => typeof window.__releaseTutorReply === "function");
  await page.evaluate(() => window.__releaseTutorReply());
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("Here is my reply");
  await expect(dots).toHaveCount(0);

  await page.waitForFunction(() => typeof window.__finishTutorReply === "function");
  await page.evaluate(() => window.__finishTutorReply());
});

test("an attachment shows a filling pie while it uploads", async ({ page, app, browserName }) => {
  test.skip(browserName !== "chromium", "upload throttling needs Chromium's DevTools protocol");
  await prepareReview(page, app, 1);

  // A real PNG padded to about 1 MB (image readers ignore trailing bytes), uploaded at 256 KB/s
  // so the upload takes several seconds.
  const small = imageFile("big.png");
  const file = { ...small, buffer: Buffer.concat([small.buffer, Buffer.alloc(1024 * 1024)]) };
  await page.locator('[data-testid="tutor-image-input"]').setInputFiles(file);
  await expect(page.locator('[data-testid="tutor-pending-image"]')).toBeVisible();

  const cdp = await page.context().newCDPSession(page);
  await cdp.send("Network.enable");
  await cdp.send("Network.emulateNetworkConditions", {
    offline: false,
    latency: 0,
    downloadThroughput: -1,
    uploadThroughput: 256 * 1024,
  });

  await page.locator('[data-testid="tutor-send-button"]').click();
  const pie = page.locator('[data-testid="upload-progress"]');
  await expect(pie).toBeVisible();
  // Partway through, the pie shows a fraction that is neither empty nor full.
  await expect
    .poll(async () => Number(await pie.getAttribute("aria-valuenow")), { timeout: 15000 })
    .toBeGreaterThan(0);
  const midway = Number(await pie.getAttribute("aria-valuenow"));
  expect(midway).toBeLessThan(100);

  // Once the upload finishes the pie goes away and the reply arrives as usual.
  await expect(page.locator('[data-testid="tutor-transcript"]')).toContainText("I can see 1 attached file.", {
    timeout: 30000,
  });
  await expect(pie).toHaveCount(0);
});
