import { expect, test } from "@playwright/test";
import { readFile } from "node:fs/promises";
import { authenticate, fixtures } from "./auth-helper";

test("business assignment, audited CSV, batch tags and separate renewal approval", async ({
  page,
  browser,
}) => {
  test.setTimeout(60000);
  await authenticate(page, "business");
  await page.goto("/");
  await page.getByRole("link", { name: "云端台账", exact: true }).click();
  await page
    .getByRole("button", { name: "查看 browser-alpha.example 云端详情" })
    .click();
  await page.getByRole("button", { name: "编辑业务信息", exact: true }).click();
  await page
    .getByRole("combobox", { name: "负责人", exact: true })
    .selectOption({ label: fixtures.accounts.cloudreader.username });
  await page.getByLabel("业务用途", { exact: true }).fill("官网与业务入口");
  await page.getByLabel("标签（逗号分隔，最多 10 个）").fill("品牌，核心");
  await page.getByRole("button", { name: "保存业务信息", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("业务信息已保存");
  await page.getByRole("button", { name: "关闭云端详情" }).click();
  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("button", { name: "导出当前筛选 CSV" }).click();
  const download = await downloadPromise;
  const csv = await readFile((await download.path())!, "utf8");
  expect(csv).toContain("官网与业务入口");
  expect(csv).toContain("browser-alpha.example");
  await page.getByRole("checkbox", { name: "选择本页全部域名" }).check();
  await page.getByRole("button", { name: "批量维护（2）" }).click();
  await page.getByLabel("标签（留空将清除）").fill("待复核");
  await page
    .getByRole("checkbox", { name: "确认对这 2 个域名执行以上变更" })
    .check();
  await page.getByRole("button", { name: "确认批量保存" }).click();
  await expect(page.getByRole("list", { name: "批量操作结果" })).toContainText(
    "已保存",
  );
  await page.getByRole("button", { name: "关闭批量维护" }).click();
  await page
    .getByRole("button", { name: "查看 browser-alpha.example 云端详情" })
    .click();
  await page.getByRole("button", { name: "发起续费／放弃申请" }).click();
  await page.getByLabel("申请理由").fill("业务继续使用，请安排续费");
  await page.getByRole("button", { name: "提交申请", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("申请已提交");
  await page.getByRole("button", { name: "关闭云端详情" }).click();
  await page.getByRole("link", { name: "续费工作台", exact: true }).click();
  await expect(page.locator("tbody")).toContainText("待审批");
  await page
    .getByRole("button", { name: "处理 browser-alpha.example 申请" })
    .click();
  await expect(page.getByRole("dialog")).toContainText(
    "业务继续使用，请安排续费",
  );
  await expect(
    page.getByRole("button", { name: "批准", exact: true }),
  ).toHaveCount(0);
  await page.getByRole("button", { name: "关闭申请详情" }).click();
  const reviewer = await browser.newContext({
    baseURL: new URL(page.url()).origin,
    ignoreHTTPSErrors: true,
  });
  try {
    const other = await reviewer.newPage();
    await authenticate(other, "reviewer");
    await other.goto("/");
    await other.getByRole("link", { name: "续费工作台", exact: true }).click();
    await other
      .getByRole("button", { name: "处理 browser-alpha.example 申请" })
      .click();
    await other
      .getByLabel("处理说明（审批意见／执行记录／撤销原因）")
      .fill("同意续费，按业务计划执行");
    await other.getByRole("button", { name: "批准", exact: true }).click();
    await expect(other.getByRole("dialog")).toContainText("待执行");
    await expect(
      other.getByRole("button", { name: "登记执行", exact: true }),
    ).toHaveCount(0);
  } finally {
    await reviewer.close();
  }
  await page.getByRole("button", { name: "刷新申请" }).click();
  await expect(page.locator("tbody")).toContainText("待执行");
  await page
    .getByRole("button", { name: "处理 browser-alpha.example 申请" })
    .click();
  await page
    .getByLabel("处理说明（审批意见／执行记录／撤销原因）")
    .fill("隔离测试中的模拟执行记录，不代表真实云操作");
  await page.getByRole("button", { name: "登记执行", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("待核验");
  await expect(page.getByRole("dialog")).toContainText(
    "同意续费，按业务计划执行",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: "../artifacts/phase4-renewal-390.png",
    fullPage: true,
  });
});
