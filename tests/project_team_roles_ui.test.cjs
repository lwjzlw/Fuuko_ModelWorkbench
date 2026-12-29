// Project team roles, history scores, ratings and budget warnings: synthetic HTTP fixture + real browser.
const fs = require('fs');
const path = require('path');
const http = require('http');
const assert = require('assert');
const env = require('./browser_env.cjs');
const {chromium} = env.loadPlaywright();
const root = path.resolve(__dirname, '..');
const output = env.outputDir('project-team-roles');
const projectId = 'a'.repeat(32), chatId = 'b'.repeat(32);
const provider = {id: 'p_main', label: '主来源', protocol: 'responses', configured: true, model: 'model-x', models: [{id: 'model-x', capabilities: ['text', 'tools']}]};
const route = (id, label) => ({route_id: id, provider: id.split('::')[0], model: id.split('::')[1], label, harness: 'MW', service_origin: 'official', operator: '测试', account_pool: '甲', available: true, allowed: true, observations: []});
const routes = [route('p_main::model-x', '模型 X · 主来源'), route('p_codex::astra', 'Astra · Codex'), route('p_claude::opus', 'Opus · Claude Code')];
const project = {id: projectId, name: '岗位验证', path: 'D:/Synthetic/Team', kind: 'regular', archived: false};
const defaults = {revision: 3, project_id: projectId, overrides: [], inherited: [], strategy: 'balanced', allowed_routes: ['p_codex::astra'],
  coordinator: {route_id: 'p_main::model-x', effort: 'high'}, role_bindings: {backend: {route_id: 'p_codex::astra', effort: 'high'}},
  route_profiles: {}, review_policy: 'independent', workspace_policy: 'shared', max_cash: null, cash_currency: 'CNY', max_runtime: null, max_steps: null};
let saved = structuredClone(defaults);
const scores = {rubric_version: 1, roles: [
  {role: 'backend', routes: [{route_id: 'p_codex::astra', label: 'Astra', samples: 2, task_samples: 1, delivery_rate: 1, relay_tasks: 1, relay_in: 1, relay_out: 0, first_pass_rate: 0.5, accept_rate: 1, avg_revisions: 0.5, median_duration_ms: 600000, user_stars: null, user_samples: 0, independent_samples: 2, score: 0.6, low_sample: true},
                             {route_id: 'p_claude::opus', label: 'Opus', samples: 6, first_pass_rate: 0.83, accept_rate: 1, avg_revisions: 0.17, median_duration_ms: 420000, user_stars: 4.5, user_samples: 2, independent_samples: 6, score: 0.86, low_sample: false}]},
  {role: null, routes: [{route_id: 'p_main::model-x', label: 'X', samples: 1, first_pass_rate: 1, accept_rate: 1, avg_revisions: 0, median_duration_ms: null, user_stars: null, user_samples: 0, independent_samples: 0, score: 0.6, low_sample: true}]}],
  configs: [], suggestions: [{role: 'backend', current_route_id: 'p_codex::astra', suggested_route_id: 'p_claude::opus', reason: '提示：候选已有 6 次尝试，收缩评分高出 0.26'}]};
const team = {id: 'team-1', chat_id: chatId, project_id: projectId, goal: '前后端联调', status: 'active', budget_unlimited: ['max_cash', 'max_runtime', 'max_steps'], rating: null,
  tasks: [
    {id: 'task-be', title: '后端接口', goal: '新增评分接口', status: 'accepted', role: 'backend', dependencies: [], write_scope: ['src/api.py'], resources: [], rating: null,
     attempts: [{id: 'att-1', number: 1, status: 'accepted', route: routes[1], selection: {source: 'role', role: 'backend', reasons: ['岗位绑定：后端']}, permission: 'full'}]},
    {id: 'task-rv', title: '独立审查', goal: '核对接口', status: 'running', role: 'reviewer', dependencies: ['task-be'], write_scope: [], resources: [], review_targets: [{task_id: 'task-be', manifest_sha256: 'f'.repeat(64)}],
     attempts: [{id: 'att-2', number: 1, status: 'running', route: routes[2], selection: {source: 'recommend', role: 'reviewer', reasons: ['审查历史：3 次，首次通过 67%']}, permission: 'full'}]}],
  messages: [], cost: {}};
const chat = {id: chatId, title: '岗位验证', project_id: projectId, provider: provider.id, model: provider.model, origin: 'human', messages: [], links: [], archived: false, team_selection: {mode: 'auto'}, team};
const requests = [], errors = [];
const reply = (res, value, code = 200) => {res.writeHead(code, {'Content-Type': 'application/json; charset=utf-8'}); res.end(JSON.stringify(value));};
async function handle(req, res) {
  const url = new URL(req.url, 'http://fixture'); let text = ''; for await (const part of req) text += part;
  const body = text ? JSON.parse(text) : null; requests.push({path: url.pathname, query: url.search, body});
  if (url.pathname === '/api/bootstrap') return reply(res, {providers: [provider], projects: [project], default_provider: provider.id, default_model: provider.model, default_mode: 'full'});
  if (url.pathname === '/api/chats') return reply(res, {chats: [chat]});
  if (url.pathname === '/api/chat') return reply(res, {chat});
  if (url.pathname === '/api/team/presets') return reply(res, {revision: 1, presets: [], history: []});
  if (url.pathname === '/api/team/settings') {
    if (body) {const patch = {...body.settings}; delete patch.revision; saved = {...saved, ...patch, revision: saved.revision + 1}; return reply(res, {settings: saved, routes});}
    return reply(res, {settings: saved, routes});
  }
  if (url.pathname === '/api/team/routes') return reply(res, {routes});
  if (url.pathname === '/api/team/scores') return reply(res, scores);
  if (url.pathname === '/api/team/rate') {
    const rating = {stars: body.stars, tags: body.tags, note: body.note, updated_at: '2026-12-11T10:00:00Z'};
    if (body.task_id) team.tasks.find(t => t.id === body.task_id).rating = rating; else team.rating = rating;
    return reply(res, {rating});
  }
  if (url.pathname === '/api/team') return reply(res, {team});
  if (url.pathname === '/api/runs/active') return reply(res, {runs: []});
  if (url.pathname.startsWith('/api/')) return reply(res, {ok: true, items: [], chats: [], runs: [], next_offset: null});
  const file = path.resolve(root, 'static', url.pathname === '/' ? 'index.html' : decodeURIComponent(url.pathname.slice(1))), base = path.resolve(root, 'static') + path.sep;
  if (!file.startsWith(base) || !fs.existsSync(file)) return res.writeHead(404).end();
  res.writeHead(200, {'Content-Type': ({'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css'})[path.extname(file)] || 'application/octet-stream'});
  res.end(fs.readFileSync(file));
}
const evidence = {passed: false, output, checks: [], failures: []};
async function check(name, fn) {try {await fn(); evidence.checks.push(name);} catch (error) {evidence.failures.push({name, error: String(error.stack || error)});}}

(async () => {
  const server = http.createServer((req, res) => handle(req, res).catch(e => {errors.push(e.message); reply(res, {error: e.message}, 500);}));
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const base = 'http://127.0.0.1:' + server.address().port;
  const browser = await chromium.launch({channel: 'msedge', headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}});
    page.setDefaultTimeout(15000); page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
    await page.goto(base + '/#token=synthetic&chat=' + chatId);
    await page.waitForFunction(id => typeof state !== 'undefined' && state.chat?.id === id, chatId);
    await page.evaluate(() => MWTeam.openSettings('team'));
    await page.locator('#teamCoordinator').waitFor();
    await check('legacy settings default to classic without extra copy', async () => {
      assert.equal(await page.inputValue('#teamDeliveryPolicy'), 'classic');
      assert.equal(await page.locator('#teamDeliveryHelp').isVisible(),false);
    });
    await check('coordinator on top, four member roles folded by default', async () => {
      assert.equal(await page.locator('.team-role-card').count(), 4);
      assert.equal(await page.locator('.team-basics #teamCoordinator').count(), 1);
      assert.equal(await page.locator('#teamRole_backend').isVisible(),false);
      assert.equal(requests.filter(r=>r.path==='/api/team/scores').length,0);
      await page.locator('#teamRolesGroup > summary').click();
      assert.equal(await page.locator('#teamRole_backend').inputValue(), 'p_codex::astra');
      assert.equal(await page.locator('#teamRoleEffort_backend').inputValue(), 'high');
    });
    await check('history and a suggestion appear on the backend card', async () => {
      await page.waitForFunction(() => document.querySelector('.team-role-card[data-role="backend"] .team-role-history')?.textContent.includes('样本不足'));
      const text = await page.locator('.team-role-card[data-role="backend"] .team-role-history').innerText();
      assert.match(text, /2 次/); assert.match(text, /Opus · Claude Code/);
    });
    await check('budget summary responds to limits', async () => {
      assert.equal(await page.innerText('#teamBudgetGroupValue'), '未设置');
      await page.locator('#teamBudgetGroup > summary').click();
      await page.locator('#teamMaxSteps').fill('400');
      assert.equal(await page.innerText('#teamBudgetGroupValue'), '已设 1 项');
    });
    await check('save locates invalid folded budgets and keeps new preset names', async () => {
      await page.locator('#teamMaxSteps').fill('0');
      await page.locator('#teamBudgetGroup > summary').click();
      await page.getByRole('button', {name: '保存设置', exact: true}).click();
      assert(await page.locator('#teamMaxSteps').isVisible());
      assert.equal(requests.filter(r => r.path === '/api/team/settings' && r.body).length,0);
      await page.locator('#teamMaxSteps').fill('400');
      await page.locator('#teamPresetsGroup > summary').click();
      await page.locator('#teamPresetName').fill('待保存的名称');
      await page.locator('#teamPresetsGroup > summary').click();
      await page.getByRole('button', {name: '保存设置', exact: true}).click();
      await page.locator('#teamSettingsSaved', {hasText:'预设未保存'}).waitFor();
      assert.equal(await page.inputValue('#teamPresetName'), '待保存的名称');
      await page.locator('#teamPresetsGroup > summary').click();
      await page.locator('#teamPresetName').fill('');
      await page.locator('#teamPresetsGroup > summary').click();
      await page.locator('#teamMaxSteps').fill('401');
    });
    await check('adopting the suggestion and binding a reviewer saves role_bindings with allowed routes', async () => {
      await page.locator('.team-role-card[data-role="backend"] .team-role-tip button').click();
      assert.equal(await page.locator('#teamRole_backend').inputValue(), 'p_claude::opus');
      await page.selectOption('#teamRole_reviewer', 'p_main::model-x');
      assert.equal(await page.locator('#teamRouteList input[value="p_main::model-x"]').isChecked(), true);
      await page.getByRole('button', {name: '保存设置', exact: true}).click();
      await page.waitForFunction(() => document.querySelector('#teamSettingsSaved')?.textContent && !document.querySelector('#teamSettingsSaved').textContent.includes('未保存'));
      const sent = requests.filter(r => r.path === '/api/team/settings' && r.body).pop().body.settings;
      assert.deepEqual(sent.role_bindings, {backend: {route_id: 'p_claude::opus', effort: 'high'}, reviewer: {route_id: 'p_main::model-x'}});
      for (const id of ['p_claude::opus', 'p_main::model-x', 'p_codex::astra']) assert(sent.allowed_routes.includes(id), id);
      assert.equal(sent.max_steps, 401);
    });
    await page.locator('#teamRolesGroup').evaluate(n => n.scrollIntoView({block: 'start'}));
    await page.screenshot({path: path.join(output, 'roles-settings.png')});
    await page.evaluate(() => document.querySelector('#settingsDialog').close());
    await page.evaluate(() => MWTeam.open());
    await page.locator('#projectTeamDialog .team-task-button').first().waitFor();
    await check('wish context and user updates are visible as text, classic keeps its previous panel', async () => {
      assert.equal(await page.locator('.team-delivery-context').count(), 0);
      const text = '保留深色模式 <img src=x onerror="window.__bad=true">';
      team.delivery = {policy: 'wish', current_request: '只改窄屏', latest_update: {text},
                       criteria_count: 0, warning: '缺少项目级验收 <em>范围</em>'};
      team.messages = [{kind: 'user_update', text}];
      await page.evaluate(() => MWTeam.refresh());
      const section = page.locator('.team-delivery-context');
      assert.match(await section.innerText(), /许愿式/);
      assert.match(await section.innerText(), /只改窄屏/);
      assert((await section.innerText()).includes(text));
      await page.getByRole('tab', {name: '成果与验收'}).click();
      assert.match(await section.innerText(), /缺少项目级验收 <em>范围<\/em>/);
      assert.equal(await section.locator('img,em').count(), 0);
      await page.getByRole('tab', {name: '合作记录'}).click();
      assert.match(await page.locator('.team-message-heading').innerText(), /用户补充/);
      assert.equal(await page.locator('.team-message img').count(), 0);
      assert.equal(await page.evaluate(() => window.__bad), undefined);
      await page.getByRole('tab', {name: '任务与分工'}).click();
    });
    await check('budget details stay under costs and tasks show role, selection and permission', async () => {
      assert.equal(await page.locator('#projectTeamDialog .team-budget-line').count(), 0);
      await page.getByRole('tab', {name: '成本与用量'}).click();
      assert.match(await page.locator('#projectTeamDialog .team-budget-line').innerText(), /未设上限 · 现金、运行时间、模型步骤/);
      await page.getByRole('tab', {name: '任务与分工'}).click();
      assert.match(await page.locator('.team-task-button').first().innerText(), /后端/);
      const detail = await page.locator('.team-task-detail').innerText();
      assert.match(detail, /岗位绑定 · 后端/); assert.doesNotMatch(detail, /后端：岗位绑定/); assert.match(detail, /完全访问/);
      await page.locator('.team-task-button').nth(1).click();
      const review = await page.locator('.team-task-detail').innerText();
      assert.match(review, /审查对象\s*后端接口 · 版本 ffffffffffff/); assert.match(review, /审查成员可写入/);
    });
    await check('task rating posts task_id, stars and tags', async () => {
      await page.locator('.team-task-button').first().click();
      const rating = page.locator('.team-task-detail .team-rating');
      await rating.locator('.team-star').nth(3).click();
      await rating.getByRole('button', {name: '一次到位'}).click();
      await rating.getByRole('button', {name: '保存评价'}).click();
      await page.waitForFunction(() => document.querySelector('.team-task-detail .team-rating')?.textContent.includes('当前评价：4★'));
      const sent = requests.filter(r => r.path === '/api/team/rate').pop().body;
      assert.deepEqual({task: sent.task_id, stars: sent.stars, tags: sent.tags}, {task: 'task-be', stars: 4, tags: ['一次到位']});
    });
    await check('withdrawn tasks retain older records without counting as accepted, restoration requires a new review', async () => {
      team.delivery = {policy: 'wish', current_request: '先完成前后端联调', latest_update: {text: '本轮只需要预览，暂不做导出。'},
                       criteria_count: 1, warning: '项目标准尚未对当前成果验收通过。'};
      team.criteria = [{id: 'preview', description: '能预览接口返回结果'}];
      team.review = {verdict: 'accepted', current: false, note: '变更前的项目验收'};
      const reason = '用户明确要求本轮不做导出 <em>仅保留预览</em>';
      const task = {id: 'task-out', title: '导出文件', goal: '生成导出文件', status: 'withdrawn',
        scope_change: {action: 'withdraw', reason, previous_status: 'accepted'},
        attempts: [{id: 'out-1', number: 1, status: 'accepted', route: routes[1]}],
        publication: {version: 1, summary: '旧版导出文件'},
        review: {verdict: 'accepted', current: false, note: '旧版验收记录'}};
      team.tasks.push(task, {id: 'task-plan', title: '未开始的分工', status: 'withdrawn',
        scope_change: {action: 'withdraw', reason: '取消后续整理', previous_status: 'planned'}});
      await page.evaluate(() => MWTeam.refresh());
      const row = page.locator('[data-task-id="task-out"]');
      assert.match(await row.innerText(), /已移出/);
      await row.click();
      const detail = page.locator('.team-task-detail');
      assert((await detail.innerText()).includes(reason));
      assert.doesNotMatch(await detail.innerText(), /标准通过|旧版导出文件/);
      assert.equal(await detail.locator('em,.team-rating').count(), 0);
      await detail.locator('.team-scope-history > summary').click();
      assert.match(await detail.innerText(), /旧版导出文件/);
      await page.getByRole('tab', {name: '成果与验收'}).click();
      const removed = page.locator('.team-delivery').filter({hasText: '导出文件'});
      assert((await removed.innerText()).includes(reason));
      assert.doesNotMatch(await removed.innerText(), /标准通过|旧版导出文件/);
      assert.match(await page.locator('.team-delivery').filter({hasText: '未开始的分工'}).innerText(), /取消后续整理/);
      assert.match(await page.locator('.team-review-history').innerText(), /验收已失效/);
      assert.doesNotMatch(await page.locator('.team-review-history').innerText(), /标准通过/);
      task.scope_change.reason = '用户要求暂缓导出，仅保留预览。';
      await page.evaluate(() => MWTeam.refresh());
      await page.setViewportSize({width: 1280, height: 1040});
      await page.locator('#projectTeamDialog').evaluate(n => n.scrollTop = 0);
      await page.screenshot({path: path.join(output, 'withdrawn.png')});
      task.status = 'needs_review'; task.scope_change.action = 'restore';
      await page.evaluate(() => MWTeam.refresh());
      assert.match(await removed.innerText(), /等待审核/);
      assert.match(await removed.innerText(), /已恢复 · 原移出原因/);
      assert.doesNotMatch(await removed.innerText(), /标准通过/);
      await page.getByRole('tab', {name: '任务与分工'}).click();
      assert.match(await detail.innerText(), /原移出原因/);
      assert.match(await detail.innerText(), /等待审核/);
      await page.screenshot({path: path.join(output, 'restored.png')});
      await page.setViewportSize({width: 1280, height: 900});
      task.status = 'accepted'; task.review = {verdict: 'accepted', current: true, note: '恢复后核验通过'};
      await page.evaluate(() => MWTeam.refresh());
      assert.match(await detail.innerText(), /恢复后核验通过/);
      team.tasks.splice(-2);
    });
    await check('review tab: team rating survives a poll while typing, history table renders', async () => {
      await page.getByRole('tab', {name: '评价与历史'}).click();
      await page.locator('.team-score-table').first().waitFor();
      const rating = page.locator('#projectTeamDialog .team-content > .team-rating');
      await rating.locator('.team-star').nth(4).click();
      await rating.locator('textarea').fill('总体满意');
      await page.evaluate(() => MWTeam.refresh());
      assert.equal(await rating.locator('textarea').inputValue(), '总体满意');
      assert.equal(await rating.locator('.team-star.on').count(), 5);
      const table = await page.locator('.team-score-table').first().innerText();
      assert.match(table, /任务交付/); assert.match(table, /1 \/ 2/); assert.match(table, /1 \/ 0/);
      assert.match(table, /Opus · Claude Code/); assert.match(table, /83%/); assert.match(table, /4\.5★（2）/);
      assert.match(await page.locator('.team-history').innerText(), /未指定岗位/);
      await rating.getByRole('button', {name: '保存评价'}).click();
      await page.waitForFunction(() => document.querySelector('#projectTeamDialog .team-content > .team-rating')?.textContent.includes('当前评价：5★'));
      const sent = requests.filter(r => r.path === '/api/team/rate').pop().body;
      assert.equal(sent.task_id, undefined); assert.equal(sent.stars, 5); assert.equal(sent.note, '总体满意');
    });
    await page.screenshot({path: path.join(output, 'review-tab.png')});
    await check('narrow layout has no horizontal overflow', async () => {
      await page.setViewportSize({width: 390, height: 844});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1));
    });
    await check('no page errors', async () => assert.deepEqual(errors, []));
  } finally {
    await browser.close(); server.close();
  }
  evidence.passed = evidence.failures.length === 0;
})().catch(e => evidence.failures.push({name: 'fixture', error: String(e.stack || e)})).finally(() => {
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({passed: evidence.passed, checks: evidence.checks.length, failures: evidence.failures}, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
});
