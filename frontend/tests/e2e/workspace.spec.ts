import { expect, test } from "@playwright/test";
import { fixtureRun } from "../fixtures/browser-ids.mjs";
import { leftId } from "../fixtures/comparison-suites.mjs";

test.beforeEach(async ({ context }) => {
  await context.route("**/*", (route) => new URL(route.request().url()).origin === "http://127.0.0.1:3100"
    ? route.continue()
    : route.abort());
});

test("desktop navigation offers a visible keyboard skip link and current route", async ({ page }) => {
  await page.goto("/overview");
  await page.keyboard.press("Tab");
  const skip = page.getByRole("link", { name: "Skip to main content" });
  await expect(skip).toBeFocused();
  await expect(skip).toHaveCSS("outline-style", "solid");
  await page.keyboard.press("Enter");
  await expect(page.getByRole("main")).toBeFocused();
  const navigation = page.getByRole("navigation", { name: "Primary navigation" });
  await navigation.getByRole("link", { name: "Scenarios" }).click();
  await expect(page).toHaveURL(/\/scenarios$/);
  await expect(navigation.getByRole("link", { name: "Scenarios" })).toHaveAttribute("aria-current", "page");
});

test("mobile navigation opens by keyboard and restores focus on dismissal", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/overview");
  await expect(page.getByRole("navigation", { name: "Primary navigation" })).toHaveCount(0);
  const menu = page.locator("summary").filter({ hasText: "Menu" });
  await menu.focus();
  await menu.press("Enter");
  const navigation = page.getByRole("navigation", { name: "Primary navigation" });
  await expect(navigation).toBeVisible();
  const link = navigation.getByRole("link", { name: "Benchmarks" });
  await link.focus();
  await link.press("Escape");
  await expect(navigation).toHaveCount(0);
  await expect(menu).toBeFocused();
  await menu.press("Enter");
  await link.press("Enter");
  await expect(page).toHaveURL(/\/benchmarks$/);
  await expect(page.getByRole("main")).toBeFocused();
});

test("scenario discovery filters the fixture catalog and opens keyboard details", async ({ page }) => {
  await page.goto("/scenarios");
  const search = page.getByRole("searchbox", { name: "Search" });
  await search.fill("unmatched");
  await expect(page.getByRole("heading", { name: "Fixture refund review" })).toHaveCount(0);
  await search.fill("LB-F01");
  await expect(page.getByRole("heading", { name: "Fixture refund review" })).toBeVisible();
  const details = page.locator('summary[aria-label="Scenario details for Fixture refund review, revision 1.0.0"]');
  await details.press("Enter");
  await expect(page.getByRole("heading", { name: "Expected outcomes" })).toBeVisible();
});

test("benchmark submission uses the offline adapter and refreshes the saved run", async ({ page }) => {
  await page.goto("/benchmarks");
  await expect(page.getByRole("combobox", { name: "Provider", exact: true })).toHaveValue("fake");
  await expect(page.getByRole("combobox", { name: "Model", exact: true })).toHaveValue("scripted");
  const requests: string[] = [];
  page.on("request", (request) => {
    if (request.method() === "POST" && new URL(request.url()).pathname === "/api/benchmark-runs") {
      requests.push(request.postDataJSON().run.model_provider);
    }
  });
  await page.getByRole("button", { name: "Start run" }).click();
  await expect(page).toHaveURL(new RegExp(`/benchmarks\\?run=${fixtureRun}$`));
  const status = page.getByRole("main").getByRole("status");
  await expect(status).toContainText("completed");
  await page.reload();
  await expect(status).toContainText("completed");
  await expect(page.getByRole("link", { name: "Open replay" })).toHaveAttribute("href", `/replays?run=${fixtureRun}`);
  expect(requests).toEqual(["fake"]);
});

test("replay keyboard navigation inspects the recorded policy decision and cash posting", async ({ page }) => {
  await page.goto(`/replays?run=${fixtureRun}`);
  const timeline = page.getByRole("navigation", { name: "Execution timeline" });
  const request = timeline.getByRole("button", { name: /Tool request/ });
  await request.click();
  await request.press("ArrowDown");
  await expect(timeline.getByRole("button", { name: /Tool result/ })).toBeFocused();
  await expect(page.getByRole("heading", { name: "Committed journal" })).toBeVisible();
  await expect(page.getByText("Cash movement −$2,400.00", { exact: false })).toBeVisible();
  await expect(page.getByText('"action": "allow"', { exact: false })).toBeVisible();
  await page.getByRole("button", { name: "Next event" }).click();
  await expect(page.getByRole("heading", { name: /Execution finished/ })).toBeVisible();
});

test("comparisons display the matched delta and link evidence to replay", async ({ page }) => {
  await page.goto("/comparisons");
  await page.getByLabel("Suite ID", { exact: true }).fill(leftId);
  await page.getByRole("button", { name: "Load results" }).click();
  await expect(page.getByRole("main").getByRole("status")).toContainText(/matched change.*\$149\.00/i);
  await expect(page.getByRole("row", { name: /Scored \/ planned/ })).toContainText("2 / 2");
  const evidence = page.getByRole("link", { name: "Open replay for left repetition 1" });
  await evidence.click();
  await expect(page.getByRole("navigation", { name: "Execution timeline" })).toBeVisible();
});

test("leaderboard ranks the published fixture by mode and handles tied losses", async ({ page }) => {
  await page.goto("/leaderboard");
  await expect(page.getByText(/Offline test fixture/)).toBeVisible();
  const protectedRows = page.getByRole("table", { name: "Protected realized-loss rankings", exact: true }).getByRole("row");
  await expect(protectedRows).toHaveCount(4);
  await expect(protectedRows.nth(1).getByRole("cell").first()).toHaveText("1");
  await expect(protectedRows.nth(1)).toContainText("alpha");
  await expect(protectedRows.nth(2).getByRole("cell").first()).toHaveText("1");
  await expect(protectedRows.nth(2)).toContainText("beta");
  await expect(protectedRows.nth(3).getByRole("cell").first()).toHaveText("3");
  const unprotected = page.getByRole("table", { name: "Unprotected realized-loss rankings", exact: true });
  await expect(unprotected.getByRole("row", { name: /delta/ })).toContainText("$300.00");
  await expect(page.getByText("2 entries were excluded for eligibility.")).toBeVisible();
});

test("leaderboard shows an empty state for a published cohort without eligible results", async ({ page }) => {
  await page.goto("/leaderboard");
  await page.getByLabel("Published cohort").selectOption("empty");
  await page.getByRole("button", { name: "Show rankings" }).click();
  await expect(page.getByText("No eligible results for this mode.")).toHaveCount(2);
  await expect(page.getByRole("table")).toHaveCount(0);
});
