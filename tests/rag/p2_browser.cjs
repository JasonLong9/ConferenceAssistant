// Real Chrome smoke test using an ephemeral production test account.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.P0_PLAYWRIGHT_MODULE ||
  path.resolve(__dirname, "../../.tmp/ui-check/node_modules/playwright-core"));

async function main() {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const errors = [];
  const ids = JSON.parse(process.env.P2_TEST_MEETINGS);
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
    for (const id of ids) {
      const select = page.getByRole("combobox", { name: "选择跨会议范围" });
      await select.click();
      await select.fill(id);
      await page.locator(".ant-select-item-option", { hasText: id }).click();
    }
    await page.getByLabel("问题").fill("分别总结这两场会议的会后安排和待办事项。");
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200, { timeout: 90000 }),
      page.getByRole("button", { name: "提问", exact: true }).click(),
    ]);
    assert.deepEqual(response.request().postDataJSON().meeting_ids.sort(), ids.slice().sort());
    const body = await response.json();
    assert.equal(body.status, "answered");
    assert.equal(new Set(body.sources.map(source => source.meeting_id)).size, 2);
    const turn = page.locator(".turn").last();
    await turn.locator(".answer").waitFor();
    const seeks = [];
    for (const id of ids) {
      const index = body.sources.findIndex(source => source.meeting_id === id && source.audio_task_id);
      assert.ok(index >= 0, "missing audio evidence for selected meeting");
      const source = body.sources[index];
      await page.locator(".turn").last().getByRole("button", { name: `查看出处 ${index + 1}`, exact: true }).first().click();
      await page.locator(".turn").last().locator("details").nth(index).getByRole("button", { name: /跳到录音/ }).click();
      await page.waitForFunction(time => Math.abs((document.querySelector("audio")?.currentTime ?? -100) - time) < 1, source.start_time);
      await page.locator(".transcript .playing").waitFor();
      seeks.push({ meeting_id: id, start: source.start_time });
      await page.locator("nav button", { hasText: "AI 问答" }).click();
      await page.locator(".turn").last().locator(".answer").waitFor();
    }
    await page.locator("nav button", { hasText: "待办中心" }).click();
    await page.getByText("跨会议进展", { exact: true }).waitFor();
    await page.getByRole("button", { name: /联调验收：核对公开录音一.*2 场会议/ }).click();
    await page.getByRole("button", { name: "进展记录" }).first().click();
    await page.getByText("已核对第二场录音", { exact: true }).waitFor();
    await page.screenshot({ path: path.join(process.env.P2_TEST_OUTPUT, "browser-progress.png") });
    await page.locator(".ant-modal:visible").getByRole("button", { name: "Close" }).click();
    await page.getByRole("button", { name: "查看全部待办" }).click();
    const action = JSON.parse(process.env.P2_TEST_ACTION);
    await page.locator(".action-row", { hasText: action.title }).getByRole("button", { name: `${ids[0]} · 原文`, exact: true }).click();
    await page.locator(".transcript .playing").waitFor();
    await page.waitForFunction(time => Math.abs((document.querySelector("audio")?.currentTime ?? -100) - time) < 1, action.start);
    assert.equal(errors.length, 0, errors.join("\n"));
    console.log(JSON.stringify({ account_login: true, cross_selection: true, audio_seeks: seeks,
      tracking_progress: true, action_source: true, js_errors: 0 }));
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exit(1); });
