// Real Chrome regression against the isolated P0 runner. Token lives only in env.
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require(process.env.P0_PLAYWRIGHT_MODULE ||
  path.resolve(__dirname, "../../.tmp/ui-check/node_modules/playwright-core"));

async function main() {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 860 } });
    page.setDefaultTimeout(20000);
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(process.env.P0_TEST_URL + "/app/");
    await page.getByRole("button", { name: "登录", exact: true }).click();
    await page.locator(".ant-segmented-item", { hasText: "访问令牌" }).click();
    await page.getByLabel("输入访问令牌").fill(process.env.P0_TEST_TOKEN);
    await page.locator(".ant-modal").getByRole("button", { name: "登录", exact: true }).click();
    await page.locator(".ant-modal-wrap:visible").waitFor({ state: "hidden" });
    await page.locator("nav button", { hasText: "会议库" }).click();
    await page.getByLabel("搜索会议").fill("p0-library");
    await page.locator(".meeting", { hasText: "p0-library" }).first().click();
    await page.getByText("确定全面开放四楼。").waitFor();
    await page.getByText("（人工补充，未核验原文）", { exact: true }).waitFor();
    await page.locator(".version-select").click();
    await page.locator(".ant-select-item-option", { hasText: "第 1 版" }).click();
    await page.getByText("当前正在查看历史版本").waitFor();
    await page.getByRole("button", { name: "就这场会议提问" }).click();
    await page.getByText("正在针对所选会议版本提问").waitFor();
    await page.getByLabel("问题").fill("会议作出了哪些决定？");
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200, { timeout: 80000 }),
      page.getByRole("button", { name: "提问", exact: true }).click(),
    ]);
    assert.equal(response.request().postDataJSON().task_id, process.env.P0_TEST_OLD_TASK);
    const answer = await response.json();
    assert.match(answer.answer, /三楼暂不开放|三楼不开放/);
    assert.doesNotMatch(answer.answer, /全面开放四楼/);
    const turn = page.locator(".turn").last();
    await turn.waitFor();
    await turn.locator("details summary").first().click();
    await turn.getByRole("button", { name: "定位原文" }).first().click();
    await page.getByText("当前正在查看历史版本").waitFor();
    await page.locator(".transcript .playing").waitFor();
    assert.match(await page.locator(".transcript .playing").innerText(), /一楼|三楼/);
    await page.screenshot({ path: path.join(process.env.P0_TEST_OUTPUT, "browser-citation.png") });
    let audioSeek = false;
    if (process.env.P0_TEST_AUDIO_TASK) {
      await page.locator("nav button", { hasText: "会议库" }).click();
      await page.getByLabel("搜索会议").fill("p0-public-audio");
      await page.locator(".meeting", { hasText: "p0-public-audio" }).first().click();
      await page.getByRole("button", { name: "就这场会议提问" }).click();
      await page.getByLabel("问题").fill("原文提到4月11日表决的结果是什么？");
      const [audioResponse] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith("/api/agent/ask") && r.status() === 200, { timeout: 80000 }),
        page.getByRole("button", { name: "提问", exact: true }).click(),
      ]);
      const audioResult = await audioResponse.json();
      const source = audioResult.sources.find(s => s.audio_task_id === process.env.P0_TEST_AUDIO_TASK && s.start_time != null);
      assert.ok(source, "required version-bound audio evidence");
      const audioTurn = page.locator(".turn").last();
      await audioTurn.locator("details summary").first().click();
      await audioTurn.getByRole("button", { name: /跳到录音/ }).first().click();
      await page.waitForFunction(time => Math.abs(document.querySelector("audio")?.currentTime - time) < 1,
        source.start_time);
      await page.locator(".transcript .playing").waitFor();
      audioSeek = true;
      await page.screenshot({ path: path.join(process.env.P0_TEST_OUTPUT, "browser-audio.png") });
    }
    assert.equal(errors.length, 0, errors.join("\n"));
    console.log(JSON.stringify({ token_login: true, edit_label: true, old_version_qa: true,
      citation_navigation: true, audio_seek: audioSeek, js_errors: 0 }));
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
