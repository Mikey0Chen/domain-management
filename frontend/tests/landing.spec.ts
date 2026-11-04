import { expect, test } from "@playwright/test";
import { authenticate } from "./auth-helper";

// The regular suites run with demo data enabled. This file describes the production shape, where
// ENABLE_DEMO is refused at startup, so it only runs when pointed at such a stack.
test.skip(
  !process.env.E2E_DEMO_DISABLED,
  "set E2E_DEMO_DISABLED=true against a stack started without demo data",
);

test("without demo data, asset readers land on the cloud ledger and see no demo entries", async ({
  page,
}) => {
  await authenticate(page, "cloud");
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "云端域名台账", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "域名台账", exact: true }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("link", { name: "资产总览", exact: true }),
  ).toHaveCount(0);
  await expect(page.getByText("台账暂时无法加载")).toHaveCount(0);
  await expect(page.getByText("当前展示模拟资产。")).toHaveCount(0);
});

test("the sidebar marks the open page and follows the click", async ({
  page,
}) => {
  await authenticate(page, "cloud");
  await page.goto("/");
  const nav = page.getByRole("navigation", { name: "主导航" });
  const cloudLedger = nav.getByRole("link", { name: "云端台账", exact: true });
  const todos = nav.getByRole("link", { name: "我的待办", exact: true });
  const cloudHeading = page.getByRole("heading", {
    name: "云端域名台账",
    exact: true,
  });

  await expect(cloudHeading).toBeVisible();
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(cloudLedger).toHaveClass(/\bactive\b/);
  await expect(cloudLedger).toHaveAttribute("aria-current", "page");
  await expect(todos).not.toHaveClass(/\bactive\b/);

  await todos.click();
  await expect(cloudHeading).toBeHidden();
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(todos).toHaveClass(/\bactive\b/);
  await expect(todos).toHaveAttribute("aria-current", "page");
  await expect(cloudLedger).not.toHaveClass(/\bactive\b/);

  await cloudLedger.click();
  await expect(cloudHeading).toBeVisible();
  await expect(nav.locator("a.active")).toHaveCount(1);
  await expect(cloudLedger).toHaveClass(/\bactive\b/);
  await expect(todos).not.toHaveClass(/\bactive\b/);
});
