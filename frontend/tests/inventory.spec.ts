import { expect, test } from "@playwright/test";
import { authenticate } from "./auth-helper";

test("real API data, search, risk filters, detail and empty state", async ({
  page,
}) => {
  const errors: string[] = [];
  await authenticate(page, "inventory");
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "域名资产，一目了然。" }),
  ).toBeVisible();
  await expect(page.getByText("当前展示模拟资产。")).toBeVisible();
  await expect(page.locator("tbody tr")).toHaveCount(8);
  await page.getByLabel("搜索域名、项目或负责人").fill("atlas");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await page
    .getByRole("button", { name: "atlas.example", exact: true })
    .click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(page.getByRole("dialog").getByText("企业官网")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("dialog")).not.toBeVisible();
  await expect(
    page.getByRole("button", { name: "atlas.example", exact: true }),
  ).toBeFocused();
  await page.getByLabel("搜索域名、项目或负责人").fill("missing.example");
  await page.getByRole("button", { name: "搜索", exact: true }).click();
  await expect(page.getByText("没有匹配的域名")).toBeVisible();
  await page.getByRole("button", { name: "清除筛选" }).click();
  await expect(page.locator("tbody tr")).toHaveCount(8);
  await page.getByRole("button", { name: "30 天内到期", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(3);
  await page.getByRole("button", { name: "已过期", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(1);
  expect(errors).toEqual([]);
});

test("API failure remains visible and retry recovers", async ({ page }) => {
  await authenticate(page, "failure");
  await page.route("**/api/v1/demo/domains?**", (route) =>
    route.fulfill({ status: 503, body: "{}" }),
  );
  await page.goto("/");
  await expect(page.getByText("台账暂时无法加载")).toBeVisible();
  await page.unroute("**/api/v1/demo/domains?**");
  await page.getByRole("button", { name: "重新加载" }).click();
  await expect(page.locator("tbody tr")).toHaveCount(8);
});

test("the sidebar marks exactly one page, including the two demo entries", async ({
  page,
}) => {
  await authenticate(page, "inventory");
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "主导航" });
  const overview = nav.getByRole("link", { name: "资产总览", exact: true });
  const ledger = nav.getByRole("link", { name: "域名台账", exact: true });

  // With demo data the sidebar carries two entries for the same page, so the in-page hash has to
  // decide which one is marked; exactly one may ever be.
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(overview).toHaveClass(/\bactive\b/);

  await ledger.click();
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(ledger).toHaveClass(/\bactive\b/);
  await expect(overview).not.toHaveClass(/\bactive\b/);

  await overview.click();
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(overview).toHaveClass(/\bactive\b/);
});

test("desktop and mobile layouts keep page within viewport", async ({
  page,
}) => {
  await authenticate(page, "responsive");
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 1000 });
    await page.goto("/");
    await expect(page.locator("tbody tr")).toHaveCount(8);
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
    await page.screenshot({
      path: `../artifacts/inventory-${width}.png`,
      fullPage: true,
    });
  }
});
