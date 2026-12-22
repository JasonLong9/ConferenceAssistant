const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { chromium } = require(process.env.P0_PLAYWRIGHT_MODULE ||
  path.resolve(__dirname, "../../.tmp/ui-check/node_modules/playwright-core"));

async function main() {
  const report = JSON.parse(fs.readFileSync(process.env.P2_EXPANDED_REPORT, "utf8"));
  const prepared = JSON.parse(fs.readFileSync(process.env.P2_EXPANDED_PREPARED, "utf8"));
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 860 } });
    page.setDefaultTimeout(25000);
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(process.env.P2_TEST_URL + "/app/");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await page.getByLabel("用户名").fill(process.env.P2_TEST_USERNAME);
    await page.getByLabel("密码", { exact: true }).fill(process.env.P2_TEST_PASSWORD);
    await page.locator(".ant-modal").getByRole("button", { name: "登录", exact: true }).click();
    await page.locator(".ant-modal-wrap:visible").waitFor({ state: "hidden" });
    await page.locator("nav button", { hasText: "AI 问答" }).click();
    await page.getByRole("button", { name: "跨会议检索" }).click();
    const ids = ["launch3", "west", "launch1"].map(id => report.meetings[id].meeting_id);
    for (const id of ids) {
      const select = page.getByRole("combobox", { name: "选择跨会议范围" });
      await select.click();
      await select.fill(id);
      await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden) .ant-select-item-option", { hasText: id }).waitFor();
      await select.press("Enter");
      await page.locator(".ant-select-selection-item", { hasText: id }).waitFor();
    }
    await page.getByRole("combobox", { name: "选择跨会议范围" }).press("Escape");
    await page.locator(".ant-select-dropdown:not(.ant-select-dropdown-hidden)").waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "比较决定变化" }).click();
    assert.match(await page.getByLabel("问题").inputValue(), /冲突或变更/);
    await page.getByLabel("问题").fill("东西区冷库验收日期不同，是否是同一事项的决定冲突？分别是什么项目和日期？");
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200, { timeout: 90000 }),
      page.getByRole("button", { name: "提问", exact: true }).click(),
    ]);
    const answer = await response.json();
    assert.equal(answer.status, "answered");
    const index = answer.sources.findIndex(s => s.task_id && s.line_start != null);
    assert.ok(index >= 0, "missing source version and original text line");
    const turn = page.locator(".turn").last();
    await turn.getByRole("button", { name: `查看出处 ${index + 1}`, exact: true }).first().click();
    await turn.locator("details").nth(index).getByRole("button", { name: "定位原文" }).click();
    await page.locator(".transcript .playing").waitFor();
    await page.locator("nav button", { hasText: "待办中心" }).click();
    const task = report.tracking.completed.items[0];
    await page.locator(".action-row", { hasText: task.title }).getByRole("button", { name: "进展记录" }).click();
    await page.getByText("3月16日会议确认测试报告已提交", { exact: true }).waitFor();
    await page.getByText(/进行中 → 已完成/).first().waitFor();
    await page.getByRole("button", { name: "解除关联", exact: true }).first().waitFor();
    await page.locator(".ant-modal:visible").getByRole("button", { name: "Close" }).click();
    await page.getByRole("button", { name: "上传资料", exact: true }).click();
    await page.getByLabel("会议名称").fill("P2扩展评测-浏览器词表-" + Date.now());
    await page.getByLabel("会议文件").setInputFiles(prepared.subsidy.path);
    await page.getByLabel("专名词表").fill("教育部、行政院、卓荣泰");
    const [upload] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/process/upload") && r.status() === 200),
      page.getByRole("button", { name: "上传并处理", exact: true }).click(),
    ]);
    const uploaded = await upload.json();
    const stored = await page.evaluate(async taskId => {
      const auth = JSON.parse(localStorage.getItem("ca.session.v1"));
      const result = await fetch(`/api/process/tasks/${encodeURIComponent(taskId)}`, { headers: { Authorization: `Bearer ${auth.token}` } });
      const task = await result.json();
      return task.checkpoint?.asr_hotwords;
    }, uploaded.task_id);
    assert.equal(stored, "教育部、行政院、卓荣泰");
    await page.locator(".ant-modal:visible").getByRole("button", { name: "查看会议详情" }).waitFor({timeout: 120000});
    assert.equal(errors.length, 0, errors.join("\n"));
    console.log(JSON.stringify({ login: true, comparison: true, text_source: true, status_history: true,
      glossary_upload: true, upload_task: uploaded.task_id, js_errors: 0 }));
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exit(1); });
