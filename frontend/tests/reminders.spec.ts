import { expect, test } from "@playwright/test";
import { authenticate } from "./auth-helper";

test("owner sees expiry to-dos, acknowledges and reaches the cloud ledger", async ({
  page,
}) => {
  await authenticate(page, "cloudreader");
  await page.goto("/");
  await page.getByRole("link", { name: "我的待办", exact: true }).click();
  await expect(page.locator("tbody")).toContainText("browser-alpha.example");
  await expect(page.locator("tbody")).toContainText("30 天级别");
  await page
    .getByRole("button", { name: "处理 browser-alpha.example 待办" })
    .click();
  await expect(page.getByRole("dialog")).toContainText("browser-alpha.example");
  await page
    .getByLabel("知悉说明（记录到处理历史）")
    .fill("已知悉，将在本周发起续费申请");
  await page.getByRole("button", { name: "确认已知悉", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("已确认知悉");
  await expect(page.getByRole("dialog")).toContainText("确认知悉");
  await page.getByRole("button", { name: "在云端台账中打开" }).click();
  await expect(
    page.getByRole("heading", { name: "云端域名台账" }),
  ).toBeVisible();
  await expect(page.getByLabel("搜索云端域名、项目或负责人")).toHaveValue(
    "browser-alpha.example",
  );
  await expect(page.locator("tbody tr")).toHaveCount(1);
  await expect(page.locator("tbody")).toContainText("browser-alpha.example");
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("link", { name: "我的待办", exact: true }).click();
  await expect(page.locator("tbody")).toContainText("browser-alpha.example");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "../artifacts/phase5-todo-390.png",
    fullPage: true,
  });
});

test("domain admin sees escalation and manages notification rules", async ({
  page,
}) => {
  await authenticate(page, "cloud");
  await page.goto("/");
  await page.getByRole("link", { name: "我的待办", exact: true }).click();
  await expect(page.locator("tbody")).toContainText("browser-gamma.example");
  await expect(page.locator("tbody")).toContainText("已升级给域名管理员");
  await expect(page.locator("tbody")).toContainText("待分配");
  await page.getByRole("link", { name: "通知规则", exact: true }).click();
  await expect(page.getByText("尚未配置 SMTP 渠道")).toBeVisible();
  await page
    .getByLabel("提醒级别（到期前天数，逗号分隔）")
    .fill("45, 30, 7, 1");
  await page
    .getByLabel("管理员收件人（每行一个邮箱，接收升级与汇总）")
    .fill("ops@example.com");
  await page.getByRole("button", { name: "保存规则", exact: true }).click();
  await expect(
    page.getByText("通知规则已保存，下一次扫描起生效。"),
  ).toBeVisible();
  await page.getByRole("button", { name: "立即扫描", exact: true }).click();
  await expect(
    page.getByText("已排队扫描，worker 将在下一轮执行。"),
  ).toBeVisible();
  await page.getByRole("button", { name: "发送测试邮件", exact: true }).click();
  await expect(
    page.getByText("通知开关未启用，测试邮件已记录为已抑制。"),
  ).toBeVisible();
  await expect(page.locator("tbody")).toContainText("已抑制");
  await expect(page.getByRole("heading", { name: "运行状态" })).toBeVisible();
  await expect(page.getByText("数据库备份")).toBeVisible();
});
