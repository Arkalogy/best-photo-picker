// The first analysis asks about every model and its license in one dialog.
// It is longer than most windows: it must scroll, with its buttons in view,
// or a new user can't start an analysis at all.
import { expect, test } from "@playwright/test";

const names = Array.from({ length: 12 }, (_, i) => `Model ${i + 1}`);

for (const viewport of [
  { width: 1280, height: 860 }, // the Mac app's window
  { width: 800, height: 600 }, // its smallest
  { width: 390, height: 844 }, // a phone
]) {
  test(`model consent can be answered at ${viewport.width}x${viewport.height}`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    await page.route("**/api/v1/models/pending", (route) =>
      route.fulfill({
        json: {
          models: names.map((name) => ({ name, size_mb: 5, host: "example.com" })),
          total_mb: 60,
        },
      })
    );
    await page.route("**/acceptance/attribution-bundle", (route) =>
      route.fulfill({
        json: {
          models: names.map((name) => ({
            model_id: name,
            display_name: name,
            license: "Apache 2.0",
            terms_url: "https://example.com",
          })),
          required_checkboxes: [{ id: "ack", text: "I acknowledge the license. ".repeat(30) }],
          compressed_disclaimer: "A paragraph about licenses. ".repeat(40),
          biometric_responsibility_text: "A paragraph about faces. ".repeat(60),
        },
      })
    );
    await page.goto("/");
    await page.waitForFunction(() => typeof window.startReanalyze === "function");
    await page.evaluate(() => void window.startReanalyze());
    const dialog = page.locator("#confirm-overlay.visible .confirm-dialog");
    await expect(dialog).toBeVisible();
    expect(
      await dialog.evaluate((el) => el.scrollHeight > el.clientHeight),
      "the dialog has to be longer than the window for this test to mean anything"
    ).toBe(true);
    await expect(page.locator("#confirm-ok")).toBeInViewport({ ratio: 1 });
    await page.locator("#ml-attr-ack").click();
    await expect(page.locator("#ml-attr-ack")).toBeChecked();
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(page.locator("#confirm-overlay.visible")).toHaveCount(0);
  });
}
