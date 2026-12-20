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
    await page.locator("nav button", { hasText: "AI 问答" }).click();
    await page.locator(".assistant .panel-head .link", { hasText: "输入会议名称" }).click();
    await page.getByLabel("查询会议名称或编号").fill("mock-meeting");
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
    assert.deepEqual(errors, []);
    console.log("Browser login, cited answer and abstention passed.");
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
