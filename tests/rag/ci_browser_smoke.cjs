const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.CI_PLAYWRIGHT_MODULE ||
  path.resolve(__dirname, "../../frontend/node_modules/playwright"));

async function main() {
  const browser = await chromium.launch({ headless: true,
    ...(process.env.CI_BROWSER_CHANNEL ? { channel: process.env.CI_BROWSER_CHANNEL } : {}) });
  const errors = [];
  try {
    const page = await browser.newPage();
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(process.env.CI_TEST_URL + "/app/");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await page.locator(".ant-segmented-item", { hasText: "访问令牌" }).click();
    await page.getByLabel("输入访问令牌").fill(process.env.CI_TEST_TOKEN);
    await page.locator(".ant-modal").getByRole("button", { name: "登录", exact: true }).click();
    await page.locator(".ant-modal-wrap:visible").waitFor({ state: "hidden" });
    await page.locator("nav button", { hasText: "会议库" }).click();
    await page.getByText("示例会议 1000", { exact: true }).first().waitFor();
    await page.getByRole("button", { name: "加载更多会议" }).click();
    await page.getByText("示例会议 0950", { exact: true }).first().waitFor();
    await page.locator("nav button", { hasText: "AI 问答" }).click();
    await page.getByRole("combobox", { name: "选择会议", exact: true }).fill("Mock Planning");
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "Mock Planning Meeting" }).click();
    await page.getByLabel("问题").fill("When is the agenda review?");
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200),
      page.getByRole("button", { name: "提问", exact: true }).click(),
    ]);
    const answer = await response.json();
    assert.equal(answer.status, "answered");
    assert.equal(answer.sources[0].chunk_id, "mock-chunk-001");
    await page.locator(".turn").last().getByText(/Friday/).first().waitFor();
    await page.getByLabel("问题").fill("unknown information");
    const [refusal] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200),
      page.getByRole("button", { name: "提问", exact: true }).click(),
    ]);
    assert.equal((await refusal.json()).status, "abstained");
    await page.getByText("没有找到足够的原文依据", { exact: true }).first().waitFor();
    await page.getByRole("button", { name: "跨会议检索" }).click();
    const crossSelect = page.getByRole("combobox", { name: "选择跨会议范围" });
    await crossSelect.click();
    await crossSelect.fill("示例会议 0000");
    await page.locator(".ant-select-dropdown:visible .ant-select-item-option", { hasText: "示例会议 0000" }).click();
    await page.locator(".ant-select-selection-item", { hasText: "Mock Planning Meeting" }).first().waitFor();
    await page.locator(".ant-select-selection-item", { hasText: "示例会议 0000" }).first().waitFor();
    assert.deepEqual(errors, []);
    console.log("Browser login, filtered pagination, server-side meeting selection, cited answer and abstention passed.");
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
