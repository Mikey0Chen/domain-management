import { expect, test } from "@playwright/test";
import { authenticate, fixtures } from "./auth-helper";

test("cloud inventory distinguishes unknown and stale data and shows failed sync history", async ({
  page,
}) => {
  await authenticate(page, "cloud");
  await page.goto("/");
  await page.getByRole("link", { name: "云端台账", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(3);
  await expect(
    page.getByText("超过 24 小时未刷新", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "到期未知", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await page
    .getByRole("button", { name: "查看 browser-beta.example 云端详情" })
    .click();
  await expect(page.getByRole("dialog")).toContainText("browser-beta.example");
  await expect(page.getByRole("dialog")).toContainText("未知");
  await page.getByRole("button", { name: "关闭云端详情" }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "../artifacts/cloud-inventory-390.png",
    fullPage: true,
  });
  await page.getByRole("link", { name: "云账号与同步", exact: true }).click();
  // A shared database may hold other connections, so every check below is scoped to the
  // fixture's own row instead of assuming it is the only one on the page.
  const connection = page.getByRole("row", { name: "浏览器测试云连接" });
  await expect(connection).toBeVisible();
  await expect(connection).toContainText("阿里云");
  await expect(
    page.getByRole("row", { name: "浏览器测试腾讯云连接" }),
  ).toContainText("腾讯云");
  await expect(
    connection.getByRole("button", { name: "立即同步", exact: true }),
  ).toBeDisabled();
  await connection
    .getByRole("button", { name: "最近记录", exact: true })
    .click();
  await expect(page.getByRole("dialog")).toContainText("失败");
  await expect(page.getByRole("dialog")).toContainText("云厂商请求超时");
});

test("project owner sees only granted cloud assets and cannot enumerate connections", async ({
  page,
}) => {
  await authenticate(page, "cloudreader");
  await page.goto("/");
  await page.getByRole("link", { name: "云端台账", exact: true }).click();
  await expect(page.locator("tbody tr")).toHaveCount(2);
  await expect(page.locator("tbody")).toContainText("browser-alpha.example");
  await expect(
    page.getByRole("link", { name: "云账号与同步", exact: true }),
  ).toHaveCount(0);
  expect((await page.request.get("/api/v1/cloud/accounts")).status()).toBe(403);
  expect(
    (
      await page.request.get(
        `/api/v1/cloud/assets/${fixtures.cloud.hidden_asset_id}`,
      )
    ).status(),
  ).toBe(404);
});
