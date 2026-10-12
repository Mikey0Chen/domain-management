import { expect, test } from "@playwright/test";
import { authenticate, fixtures } from "./auth-helper";

test("password-only login preserves first-use password replacement and session security", async ({
  page,
}) => {
  const account = fixtures.accounts.login;
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "登录工作空间" }),
  ).toBeVisible();
  await page.screenshot({
    path: "../artifacts/login-desktop.png",
    fullPage: true,
  });
  expect((await page.request.get("/api/v1/demo/domains")).status()).toBe(401);
  await page.getByLabel("账号", { exact: true }).fill(account.username);
  await page.getByLabel("密码", { exact: true }).fill(account.password);
  await page.getByRole("button", { name: "登录", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "设置个人密码" }),
  ).toBeVisible();
  expect((await page.request.get("/api/v1/demo/domains")).status()).toBe(401);
  await page
    .getByLabel("新密码", { exact: true })
    .fill(account.password + "Changed!");
  await page
    .getByLabel("确认新密码", { exact: true })
    .fill(account.password + "Changed!");
  const changed = page.waitForResponse("**/api/v1/auth/password/initial");
  await page.getByRole("button", { name: "设置密码并登录" }).click();
  expect((await changed).status()).toBe(200);
  await expect(page.locator("tbody tr")).toHaveCount(8);
  const cookies = await page.context().cookies();
  const session = cookies.find((cookie) => cookie.name === "sessionid");
  expect(session?.secure).toBe(true);
  expect(session?.httpOnly).toBe(true);
  await page.getByRole("button", { name: "退出登录" }).click();
  await expect(
    page.getByRole("heading", { name: "登录工作空间" }),
  ).toBeVisible();
  expect((await page.request.get("/api/v1/demo/domains")).status()).toBe(401);
  await page.getByLabel("账号", { exact: true }).fill(account.username);
  await page
    .getByLabel("密码", { exact: true })
    .fill(account.password + "Changed!");
  const loggedIn = page.waitForResponse("**/api/v1/auth/login");
  await page.getByRole("button", { name: "登录", exact: true }).click();
  expect((await loggedIn).status()).toBe(200);
  await expect(page.locator("tbody tr")).toHaveCount(8);
  await expect(page.getByText("动态验证码", { exact: true })).toHaveCount(0);
  await page.getByRole("button", { name: "退出登录" }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "../artifacts/login-mobile.png",
    fullPage: true,
  });
});

test("security administrator can create scoped users but cannot read assets", async ({
  page,
}) => {
  await authenticate(page, "security");
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "账号与项目授权" }),
  ).toBeVisible();
  expect((await page.request.get("/api/v1/demo/domains")).status()).toBe(403);
  await page.getByRole("button", { name: "创建账号" }).click();
  await page
    .getByLabel("账号", { exact: true })
    .fill(fixtures.prefix + "created");
  await page.getByLabel("姓名或显示名称").fill("浏览器测试账号");
  await page.getByLabel("企业官网", { exact: true }).check();
  await page.getByRole("button", { name: "保存授权" }).click();
  await expect(
    page.getByText(`账号已创建：${fixtures.prefix}created`),
  ).toBeVisible();
  await page.getByRole("button", { name: "已保存，隐藏密码" }).click();
  const row = page
    .getByRole("row")
    .filter({ hasText: fixtures.prefix + "created" });
  await expect(row).toContainText("1 个项目");
  page.once("dialog", (dialog) => dialog.accept());
  await row.getByRole("button", { name: "停用", exact: true }).click();
  await expect(row).toContainText("已停用");
});
