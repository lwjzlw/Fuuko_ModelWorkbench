// End to end: real isolated Workbench HTTP service + synthetic team workers + real Edge UI.
// Binds roles in the settings UI, runs a team goal, rates the delivery and reads the history back.
const env = require('./browser_env.cjs'), {chromium} = env.loadPlaywright();
const cp = require('child_process'), fs = require('fs'), path = require('path'), assert = require('assert');
const root = path.resolve(__dirname, '..'), output = env.outputDir('project-team-roles-http');
const delay = ms => new Promise(r => setTimeout(r, ms));
const evidence = {passed: false, output, checks: [], failures: [], pageErrors: []};
async function check(name, fn) {try {await fn(); evidence.checks.push(name);} catch (error) {evidence.failures.push({name, error: String(error.stack || error)}); throw error;}}
let child, browser;
async function main() {
  child = cp.spawn(env.pythonExe(), ['-B', path.join(root, 'tests', 'test_team_runtime_integration.py'), '--serve-ui'],
    {windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'], env: {...process.env, PYTHONIOENCODING: 'utf-8', MW_TEAM_RUNTIME_FIXTURE: ''}});
  let stdout = '', stderr = ''; child.stdout.on('data', b => stdout += b); child.stderr.on('data', b => stderr += b);
  let session;
  for (let i = 0; i < 200 && !session; i++) {
    const line = stdout.split(/\r?\n/).find(x => x.startsWith('{') && x.includes('chat_id'));
    if (line) session = JSON.parse(line); else if (child.exitCode !== null) throw new Error(stderr || stdout); else await delay(50);
  }
  assert(session, stderr || 'isolated backend did not start');
  const base = 'http://127.0.0.1:' + session.port;
  browser = await chromium.launch({channel: 'msedge', headless: true});
  const page = await browser.newPage({viewport: {width: 1280, height: 900}});
  page.setDefaultTimeout(20000); page.on('pageerror', e => evidence.pageErrors.push(e.message));
  await page.route('**/*', r => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
  await page.goto(base + '/#token=' + session.token + '&chat=' + session.chat_id);
  await page.waitForFunction(id => state.chat?.id === id, session.chat_id);
  const call = (p, body) => page.evaluate(([p, body]) => api(p, body), [p, body]);

  const profile = 'team_b::fixture-model', other = 'team_a::fixture-model';
  const initial = await call('/api/team/settings');
  await call('/api/team/settings', {settings: {revision: initial.settings.revision,
    delivery_policy: 'wish', route_profiles: {[profile]: {operator: '第一版', prompt_style: 'selective'},
                                            [other]: {prompt_style: 'structured'}}}});
  await page.evaluate(() => MWTeam.openSettings('team'));
  await page.locator('#teamCoordinator').waitFor();
  await check('inherited delivery policy and folded route style', async () => {
    assert.equal(await page.inputValue('#teamDeliveryPolicy'), 'wish');
    assert.match(await page.innerText('#teamDeliveryHelp'), /成员同步已确认的补充/);
    assert.equal(await page.locator('#teamRoutesGroup').evaluate(n=>n.open), false);
    await page.selectOption('#teamDeliveryPolicy', 'verified');
    assert.match(await page.innerText('#teamDeliveryHelp'), /逐项通过验收/);
    await page.locator('#teamRoutesGroup > summary').click();
    await page.locator('[data-route-id="' + profile + '"] button').click();
    assert.equal(await page.inputValue('#teamRouteProfileprompt_style'), 'selective');
    await page.selectOption('#teamRouteProfileprompt_style', 'structured');
    await page.selectOption('#teamRouteProfileeffort', 'auto');
    assert.equal(await page.inputValue('#teamCoordinator'), '');
    assert(await page.locator('#teamCoordinatorEffort').isEnabled());
    await page.selectOption('#teamCoordinatorEffort', 'auto');
    assert.match(await page.innerText('#teamRoutePromptHelp'), /工具返回/);
    assert.doesNotMatch(await page.innerText('.team-settings-body'), /沿用各自审批设置/);
    await page.locator('#settingsDialog').evaluate(n => n.scrollTop=0);
    await page.screenshot({path: path.join(output, 'delivery-settings.png')});
    await page.locator('#teamRouteEditor').evaluate(n => n.scrollIntoView({block: 'start'}));
    await page.screenshot({path: path.join(output, 'route-settings.png')});
  });
  await check('role bindings saved through the UI are stored by the real backend', async () => {
    await page.locator('#teamRolesGroup > summary').click();
    await page.selectOption('#teamRoleEffort_secretary', 'low');
    assert.equal(await page.inputValue('#teamRole_secretary'), '');
    await page.selectOption('#teamRole_backend', 'team_b::fixture-model');
    await page.selectOption('#teamRoleEffort_backend', 'high');
    await page.selectOption('#teamRole_reviewer', 'team_a::fixture-model');
    await page.getByRole('button', {name: '保存设置', exact: true}).click();
    await page.locator('#teamSettingsSaved', {hasText: '已保存'}).waitFor();
    const saved = await call('/api/team/settings?' + new URLSearchParams({project_id: session.project_id}));
    assert.deepEqual(saved.settings.coordinator, {effort: 'auto'});
    assert.deepEqual(saved.settings.role_bindings, {secretary: {effort: 'low'}, backend: {route_id: 'team_b::fixture-model', effort: 'high'}, reviewer: {route_id: 'team_a::fixture-model'}});
    assert.deepEqual(saved.budget_unlimited, ['max_cash', 'max_runtime', 'max_steps']);
    assert.equal(saved.settings.delivery_policy, 'verified');
    assert.deepEqual(saved.settings.route_profile_overrides, {[profile]: ['effort', 'prompt_style']});
    assert.equal(saved.settings.route_profiles[profile].prompt_style, 'structured');
    assert.equal(await page.inputValue('#teamDeliveryPolicy'), 'verified');
    await call('/api/team/settings', {settings: {revision: saved.settings.revision,
      route_profiles: {[profile]: {operator: '第二版', effort: 'high', price: {currency: 'USD', input_per_million: 2}}, [other]: {prompt_style: 'selective'}}}});
    const again = await call('/api/team/settings?' + new URLSearchParams({project_id: session.project_id}));
    assert.deepEqual(again.settings.route_profiles[profile], {operator: '第二版', effort: 'auto', prompt_style: 'structured', price: {currency: 'USD', input_per_million: 2}});
    assert.equal(again.settings.route_profiles[other].prompt_style, 'selective');
  });
  await check('a binding outside the allowed routes is rejected by the backend', async () => {
    const current = await call('/api/team/settings?' + new URLSearchParams({project_id: session.project_id}));
    const error = await page.evaluate(([project, revision]) => api('/api/team/settings', {project_id: project, settings: {revision, allowed_routes: ['team_a::fixture-model'], role_bindings: {backend: {route_id: 'team_b::fixture-model'}}}}).then(() => '', e => e.message), [session.project_id, current.settings.revision]);
    assert.match(error, /允许路线/);
  });
  await page.evaluate(() => document.querySelector('#settingsDialog').close());
  await check('a team goal runs to completion with the synthetic workers', async () => {
    await page.evaluate(([chat, project]) => api('/api/send', {chat_id: chat, provider: 'team_a', model: 'fixture-model', text: '完成跨路线合成任务', mode: 'team', team_config: {mode: 'auto'}, attachment_ids: []}), [session.chat_id, session.project_id]);
    for (let i = 0; i < 300; i++) {
      const data = await call('/api/team?' + new URLSearchParams({chat_id: session.chat_id}));
      if (data.team && ['completed', 'cancelled'].includes(data.team.status)) {evidence.team = {status: data.team.status, tasks: data.team.tasks.length}; break;}
      await delay(200);
    }
    assert.equal(evidence.team?.status, 'completed', JSON.stringify(evidence.team));
  });
  await check('the panel shows selection reasons and accepts a team rating', async () => {
    await page.evaluate(() => MWTeam.open());
    await page.locator('#projectTeamDialog .team-task-button').first().waitFor();
    assert.match(await page.innerText('.team-delivery-context'), /许愿式 · 逐项验收.*项目验收已通过/);
    assert.match(await page.locator('.team-task-detail').innerText(), /选型依据/);
    await page.getByRole('tab', {name: '评价与历史'}).click();
    const rating = page.locator('#projectTeamDialog .team-content > .team-rating');
    await rating.locator('.team-star').nth(3).click();
    await rating.getByRole('button', {name: '沟通好'}).click();
    await rating.getByRole('button', {name: '保存评价'}).click();
    await page.waitForFunction(() => document.querySelector('#projectTeamDialog .team-content > .team-rating')?.textContent.includes('当前评价：4★'));
    const team = (await call('/api/team?' + new URLSearchParams({chat_id: session.chat_id}))).team;
    assert.equal(team.rating.stars, 4); assert.deepEqual(team.rating.tags, ['沟通好']);
  });
  await check('history scores come back from the real backend and render', async () => {
    const scores = await call('/api/team/scores?' + new URLSearchParams({project_id: session.project_id}));
    evidence.scores = {roles: scores.roles.map(g => ({role: g.role, routes: g.routes.map(r => [r.route_id, r.samples])})), configs: scores.configs.length};
    assert(scores.roles.length >= 1, JSON.stringify(scores));
    assert(scores.configs.some(c => c.user_samples === 1 && c.user_stars === 4), JSON.stringify(scores.configs));
    await page.waitForFunction(() => document.querySelector('.team-score-table'));
  });
  await page.screenshot({path: path.join(output, 'review-tab-real.png')});
  await check('no page errors', async () => assert.deepEqual(evidence.pageErrors, []));
  evidence.passed = true;
}
main().catch(e => {if (!evidence.failures.length) evidence.failures.push({name: 'fixture', error: String(e.stack || e)});}).finally(async () => {
  try {await browser?.close();} catch {}
  try {child?.stdin.write('\n'); await delay(1500); if (child && child.exitCode === null) child.kill();} catch {}
  fs.writeFileSync(path.join(output, 'receipt.json'), JSON.stringify(evidence, null, 2));
  console.log(JSON.stringify({passed: evidence.passed, checks: evidence.checks, failures: evidence.failures, team: evidence.team, scores: evidence.scores}, null, 2));
  process.exitCode = evidence.passed ? 0 : 1;
});
