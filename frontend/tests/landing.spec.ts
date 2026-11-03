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
