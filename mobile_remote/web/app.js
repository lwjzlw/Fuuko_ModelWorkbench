/* MW Remote: a foreground-only client. The computer remains the source of truth. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const BASE = new URL('./', location.href);
  const WEB_VERSION = '1.21.0';
  let native = window.MWNative || null; // New APKs inject the trusted-main-frame wrapper after loading.
  const APP_VERSION = /\bMWRemote\/([0-9]+\.[0-9]+\.[0-9]+)\b/.exec(navigator.userAgent)?.[1] || null;
  // An older cached HTML document can briefly coexist with a new script.
  const unified = versionAtLeast(APP_VERSION, '1.4.0') && !!$('remoteActions');
  const PREFIX = 'mw-remote-v1:';
  const storage = {
    read(key, fallback) { try { return JSON.parse(localStorage.getItem(PREFIX + key)) ?? fallback; } catch { return fallback; } },
    write(key, value) {
      // Tool references belong only to this live connection.
      const filter = key === 'cache' ? (k, v) => k === 'remote_detail' || k === 'remote_revision' ? undefined : v : undefined;
      try { localStorage.setItem(PREFIX + key, JSON.stringify(value,filter)); return true; } catch { return false; }
    },
    clear() { for (const key of Object.keys(localStorage)) if (key.startsWith(PREFIX)) localStorage.removeItem(key); }
  };
  // 阅读（1.13.0）：正文字号与字体只存在此设备，不随“退出并清除缓存”删除；电脑端在“界面配色 → 阅读”单独设置。
  const READING_KEY = 'mw-remote-reading';
  const READ_SIZES = ['compact', 'standard', 'large'], READ_FONTS = ['system', 'sans', 'serif'];
  function readingPrefs() {
    let saved = null;
    try { saved = JSON.parse(localStorage.getItem(READING_KEY)); } catch { saved = null; }
    return { size: READ_SIZES.includes(saved?.size) ? saved.size : 'standard', font: READ_FONTS.includes(saved?.font) ? saved.font : 'system' };
  }
  function applyReading(prefs = readingPrefs()) {
    const root = document.documentElement;
    if (prefs.size === 'standard') root.removeAttribute('data-read-size'); else root.dataset.readSize = prefs.size;
    if (prefs.font === 'system') root.removeAttribute('data-read-font'); else root.dataset.readFont = prefs.font;
    return prefs;
  }
  applyReading();
  const state = { token: storage.read('token', ''), bootstrap: null, chats: [], active: [], chat: null, run: null,
    selected: storage.read('selected', ''), project: '', query: '', archived: false, next: null, limit: 40,
    connected: false, chatReady: false, lastSync: 0, busy: false, syncing: false, syncVisual: false, again: false, againVisual: false, generation: 0, timer: 0, paused: false,
    drafts: storage.read('drafts', {}), requests: storage.read('requests', {}), cached: storage.read('cache', null),
    questionAnswers: storage.read('questionAnswers', {}), draftModels: storage.read('draftModels', {}),
    rendered: '', bootstrapAt: 0, controllers: new Set(), answerDrafts: storage.read('answerDrafts', {}),
    view: 'chat', settingsTab: 'connection', modes: storage.read('modes', {}), settingsScroll: 0, messageScroll: 0,
    processData: null, processBusy: false, quotaData: null, quotaBusy: false, quotaPending: new Set(), quotaCollapsed: new Set(), quotaAll: false, quotaLoading: false, quotaFolding: 0, quotaPoll: null, release: null, releaseBusy: false, updateBusy: false, editId: null,
    knownActive: null, newContent: false, attachments: storage.read('attachments', {}) };
  state.settingsTab = storage.read('settingsTab', 'connection');
  // 桌面会话保持独立身份。列表和正文只保留在本页，草稿和待核对请求仍按原 ID 保存。
  const codexState = () => ({ rows: [], more: false, filter: '', limit: 12, listError: '', detailError: '', loading: null, detail: null });
  const codex = codexState();
  const isCodex = (id = state.selected) => typeof id === 'string' && id.startsWith('codex:');
  const hasCodex = () => state.bootstrap?.codex_desktop === true;
  const codexReady = () => hasCodex() && state.chatReady && state.chat?.native_codex === true && state.chat.id === state.selected;
  const labels = { running: '进行中', pending: '处理中', complete: '已完成', completed: '已完成', error: '调用未完成', cancelled: '已停止', waiting: '等待回答' };
  const visible = () => !state.paused && document.visibilityState !== 'hidden';
  const date = value => { const d = new Date(value); return Number.isNaN(+d) ? '' : d.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }); };
  // 会话列表时间：今天 14:05 / 昨天 / 周三 / 11/02
  function listTime(value) {
    const d = new Date(value); if (Number.isNaN(+d)) return '';
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const day = Math.floor((today - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
    if (day <= 0) return d.toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' });
    if (day === 1) return '昨天';
    if (day < 7) return '周' + '日一二三四五六'[d.getDay()];
    return (d.getMonth() + 1) + '/' + d.getDate();
  }
  function dayBucket(value) {
    const d = new Date(value); if (Number.isNaN(+d)) return '更早';
    const today = new Date(); today.setHours(0, 0, 0, 0);
    const day = Math.floor((today - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
    return day <= 0 ? '今天' : day === 1 ? '昨天' : day < 7 ? '本周' : '更早';
  }
  const icon = name => { const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'), use = document.createElementNS('http://www.w3.org/2000/svg', 'use'); svg.setAttribute('class', 'icon'); svg.setAttribute('aria-hidden', 'true'); use.setAttribute('href', '#i-' + name); svg.append(use); return svg; };
  let toastTimer = 0;
  // 轻提示：成功类反馈不占用顶部警告条；可带一个点击动作。
  function toast(text, action) {
    const node = $('toast'); clearTimeout(toastTimer);
    node.textContent = text; node.hidden = false; node.classList.toggle('actionable', !!action); node.onclick = action ? () => { node.hidden = true; action(); } : null;
    toastTimer = setTimeout(() => { node.hidden = true; }, action ? 6000 : 2200);
  }
  const buzz = ms => { try { navigator.vibrate?.(ms); } catch {} };
  const element = (tag, cls, text) => { const node = document.createElement(tag); if (cls) node.className = cls; if (text !== undefined) node.textContent = String(text); return node; };
  function skeletonLines(widths) {
    const box = document.createDocumentFragment();
    for (const w of widths) box.append(element('span', 'skeleton-line ' + w));
    return box;
  }
  function emptyBlock(title, detail, iconName = 'chat') {
    const box = element('div', 'empty empty-state');
    box.append(icon(iconName), element('strong', '', title));
    if (detail) box.append(element('p', '', detail));
    return box;
  }
  function errorBlock(text) {
    const box = element('div', 'error-state');
    box.append(icon('alert'), element('p', '', text));
    return box;
  }
  function skeletonList(count = 5) {
    const wrap = element('div', 'skeleton-list'); wrap.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < count; i++) {
      const row = element('div', 'skeleton-row');
      row.append(skeletonLines([i % 2 ? 'w-70 lg' : 'w-55 lg', 'w-40']));
      wrap.append(row);
    }
    return wrap;
  }
  function skeletonMessages() {
    const wrap = element('div', 'skeleton-messages'); wrap.setAttribute('aria-hidden', 'true');
    const u = element('div', 'skeleton-msg-user'); u.append(skeletonLines(['w-85', 'w-55']));
    const a1 = element('div', 'skeleton-msg-ai'); a1.append(skeletonLines(['w-25', 'w-100 lg', 'w-85', 'w-70']));
    const a2 = element('div', 'skeleton-msg-ai'); a2.append(skeletonLines(['w-100', 'w-85', 'w-40']));
    wrap.append(u, a1, a2);
    return wrap;
  }
  function skeletonProcesses() {
    const wrap = document.createDocumentFragment();
    for (let i = 0; i < 3; i++) {
      const row = element('div', 'process-row');
      row.append(element('span', 'skeleton-line w-70'), element('span', 'skeleton-line w-55'), element('small', 'skeleton-line w-85'));
      wrap.append(row);
    }
    return wrap;
  }
  function skeletonQuota() {
    const grid = element('div', 'quota-grid'); grid.setAttribute('aria-hidden', 'true');
    for (let i = 0; i < 2; i++) {
      const card = element('div', 'skeleton-card');
      card.append(skeletonLines(['w-40 lg', 'w-55 xl', 'w-85', 'w-25']));
      grid.append(card);
    }
    return grid;
  }
  function skeletonViewer() {
    const box = element('div', 'viewer-loading skeleton-messages'); box.setAttribute('aria-label', '正在读取…');
    box.append(skeletonLines(['w-55 lg', 'w-100', 'w-85', 'w-100', 'w-70', 'w-40']));
    return box;
  }
  function notice(text = '') { $('notice').textContent = text; $('notice').hidden = !text; }
  // A proxy error may contain a full upstream URL, command or credential.
  // Connection diagnostics only expose known categories and numeric HTTP status.
  function connectionIssue(error) {
    const status = error?.status;
    if (status === 401) return {title:'口令无效',auth:true,help:'请在电脑端核对连接口令，再到设置中更换。'};
    if (status === 403) return {title:'访问被拒绝',help:'请核对电脑端的访问权限。'};
    if (status === 429) return {title:'请求过于频繁',help:'稍等片刻后再同步。'};
    if (error?.name === 'AbortError') return {title:'连接超时',help:'电脑未及时响应，请检查网络和电脑端连接服务。'};
    if (error?.offline) return {title:'手机已离线',help:'联网后会自动同步。'};
    if (status >= 500 || error?.badResponse) return {title:'电脑服务不可用',help:'请检查电脑工作台和手机连接服务是否在运行。'};
    if (error?.name === 'TypeError') return {title:'未连上电脑',help:'请检查手机网络和电脑端连接服务。'};
    return null;
  }
  function errorText(error) {
    if (error?.fileDenied) return '只能打开本会话项目内或消息中提到的文件。';
    const issue = connectionIssue(error);
    if (issue) return issue.title;
    const message = String(error?.message || '操作未完成');
    if ((state.token && message.includes(state.token)) || /https?:\/\/|Bearer\s+|(?:token|authorization|api[_-]?key)\s*[:=]|[A-Za-z]:[\\/]/i.test(message))
      return '请求未完成，请在电脑端核对。';
    return message.length > 160 ? message.slice(0,157)+'…' : message;
  }
  function markDisconnected(error) {
    state.connected = false;
    const issue = connectionIssue(error) || {title:'同步失败',help:'请检查电脑连接，或切换会话后重试。'};
    if (Number.isInteger(error?.status)) issue.help += '（HTTP '+error.status+'）';
    state.linkIssue = issue;
    if (!$('connectionAlert')) notice(issue.title);
  }
  function renderConnectionIssue() {
    const bar = $('connectionAlert');
    if (!bar) return; // Older HTML keeps its standard notice and sync controls.
    const issue = state.linkIssue, needToken = !state.token || !!issue?.auth;
    $('settings-connection').classList.toggle('needs-token',needToken);
    $('reconnect').hidden = needToken;
    $('logout').hidden = !state.token;
    bar.hidden = !issue || !state.token || state.view==='settings';
    $('connection').hidden = !bar.hidden;
    if (bar.hidden) { $('connectionDetails').open=false; return; }
    const brief = issue.title + (state.lastSync && !issue.auth ? ' · 缓存' : '');
    if ($('connectionBrief').textContent !== brief) {
      $('connectionBrief').textContent = brief;
      $('connectionDetails').open = false;
    }
    $('connectionHelp').textContent = issue.help+' 草稿不会自动发送。'+(state.lastSync?' 上次同步 '+date(state.lastSync):'');
    $('connectionRetry').textContent = issue.auth ? '设置' : state.syncVisual ? '重试中' : '重试';
    $('connectionRetry').disabled = state.syncVisual || state.busy;
  }
  $('connectionRetry')?.addEventListener('click', () => {
    if (state.linkIssue?.auth) { showSettings('connection'); $('token').focus(); }
    else sync(true,{visual:true}); // GET only. Never re-submit the last operation.
  });
  function uuid() {
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16)); bytes[6] = (bytes[6] & 15) | 64; bytes[8] = (bytes[8] & 63) | 128;
    const h = [...bytes].map(v => v.toString(16).padStart(2, '0')).join('');
    return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`;
  }
  // Only a complete live response can be reused. The offline cache has 100
  // messages at most, and editing chat settings creates a different object.
  let syncedChat = null;
  const draftOverlays = new WeakMap();
  async function api(path, body) {
    const controller = new AbortController(), mutation = body !== undefined;
    if (!mutation) state.controllers.add(controller);
    const timeout = setTimeout(() => controller.abort(), mutation ? (path === 'api/quota' ? 130000 : 60000) : 35000);
    const headers = { Authorization: 'Bearer ' + state.token, Accept: 'application/json' };
    if (!mutation && /^api\/(chat|run)\?/.test(path)) headers['X-MW-Tool-Preview'] = '1';
    const prior = !mutation && path.startsWith('api/chat?') && syncedChat &&
      (syncedChat === state.chat || draftOverlays.get(state.chat) === syncedChat) &&
      syncedChat.id === new URL(path,BASE).searchParams.get('id') && /^[a-f0-9]{64}$/i.test(syncedChat.remote_revision)
      ? syncedChat : null;
    if (prior) headers['X-MW-Chat-Revision'] = prior.remote_revision;
    let key;
    // Autosave must never become a pending send or block a real answer.
    if (mutation && path === 'api/question/draft') {
      headers['Content-Type'] = 'application/json';
      headers['X-Request-ID'] = uuid();
    } else if (mutation) {
      headers['Content-Type'] = 'application/json';
      key = JSON.stringify([path, body]);
      const previous = state.requests[key];
      headers['X-Request-ID'] = previous?.id || uuid();
      // A failed first attempt might not have reached the gateway at all.
      // Checking that attempt must never submit a new message.
      if (previous && path === 'api/codex/queue') headers['X-MW-Check-Only'] = '1';
      state.requests[key] = { id: headers['X-Request-ID'], created: previous?.created || Date.now(), chatId: previous?.chatId || body.chat_id || (path === 'api/chat/update' ? body.id : path === 'api/quota' ? '' : state.selected) };
      if (!storage.write('requests', state.requests)) { clearTimeout(timeout); throw new Error('设备无法保存发送凭据，请释放存储空间后重试。'); }
    }
    try {
      const response = await fetch(new URL(path, BASE), { method: mutation ? 'POST' : 'GET', headers,
        body: mutation ? JSON.stringify(body) : undefined, signal: controller.signal, cache: 'no-store', credentials: 'omit', redirect: 'error' });
      let data;
      try { data = await response.json(); } catch (error) {
        if (error?.name === 'AbortError') throw error;
        if (controller.signal.aborted) throw new DOMException('连接超时','AbortError');
        throw Object.assign(new Error(),{badResponse:true,status:response.status});
      }
      if (!response.ok) {
        // 5xx / 409 can mean an accepted operation whose response was lost. Retain its ID.
        const preference = path === 'api/team/selection' || path === 'api/team/director' ||
          (path === 'api/chat/update' && Object.hasOwn(body,'team_assist'));
        const selectionRejected = preference && response.status === 400 && data.code === 'upstream_error';
        if (key && (path === 'api/quota' || selectionRejected || response.status >= 400 && response.status < 500 && ['remote_error', 'unauthorized', 'question_changed'].includes(data.code))) { delete state.requests[key]; storage.write('requests', state.requests); }
        const error = new Error(typeof data.error === 'string' ? data.error : '请求未完成'); error.status = response.status;
        if (response.status === 403 && data.code === 'file_denied') error.fileDenied = true;
        if (response.status === 401) markDisconnected(error);
        if (response.status === 409 && data.code !== 'question_changed') error.message += ' 请先同步核对消息；再次提交相同内容会沿用原请求编号。';
        throw error;
      }
      if (prior && data?.unchanged === true) data.chat = prior;
      if (path === 'api/codex/queue' && data?.queued !== true) throw new Error('尚未确认排队结果，请先核对。');
      if (path === 'api/codex/open' && data?.opened !== true) throw new Error('尚未确认打开结果，请先核对。');
      if (key) { delete state.requests[key]; storage.write('requests', state.requests); }
      return data;
    } finally { clearTimeout(timeout); state.controllers.delete(controller); }
  }
  // Keep text compatible with the Android handoff bridge. Settings are keyed by the same chat ID.
  function saveDraftModel(explicit = false) {
    const id = state.selected, c = state.chat;
    if (!id || isCodex(id) || !c || c.id !== id) return;
    const old = state.draftModels[id];
    if (!$('prompt').value && !draftFiles().length) {
      if (!old) return;
      delete state.draftModels[id];
    } else {
      if ((old && !explicit) || !c.provider || !c.model) return;
      state.draftModels[id] = {provider:c.provider, model:c.model, effort:c.effort || '',
        team_selection:teamSelection(c), ...(typeof c.team_assist === 'boolean' ? {team_assist:c.team_assist} : {})};
    }
    if (!storage.write('draftModels', state.draftModels)) toast('草稿设置保存失败，请检查设备空间。');
  }
  function withDraftModel(chat) {
    const model = state.draftModels[chat?.id];
    if (!chat || !model || isCodex(chat.id) || (!state.drafts[chat.id] && !draftFiles(chat.id).length)) return chat;
    if (Object.entries(model).every(([k,v]) => sameData(chat[k],v))) return chat;
    // Do not mutate the full-response cache, which is validated using the server revision.
    const overlay = {...chat,...model};
    draftOverlays.set(overlay,chat);
    return overlay;
  }
  function draftModelIssue() {
    if (!state.chat || isRunning() || isCodex() || !state.chatReady || teamSelection(state.chat)) return '';
    const p = selectedProvider();
    if (!p || p.configured === false || p.picker_unavailable)
      return '来源「' + (p?.label || state.chat.provider) + '」不可用，点上方模型重新选择。';
    if (state.draftModels[state.chat.id] && p.models_loaded === true && p.models?.length &&
        !p.models.some(m => displaysModel(m,state.chat.model)))
      return '草稿模型「' + state.chat.model + '」已不在来源目录，请点上方模型重新选择。';
    if (state.chat.effort && effortKey === chatEffortKey(state.chat) && effortCap?.mode === 'level' && !currentEffort())
      return '草稿推理强度「' + state.chat.effort + '」不可用，请重新选择。';
    return '';
  }
  function clearSentDraft(id, original) {
    if (state.drafts[id] !== original) return;
    delete state.drafts[id]; delete state.answerDrafts[id]; delete state.draftModels[id];
    storage.write('answerDrafts',state.answerDrafts); storage.write('drafts',state.drafts); storage.write('draftModels',state.draftModels);
    if (state.selected === id && $('prompt').value === original) $('prompt').value = '';
  }
  function saveDraft() {
    if (!state.selected) return;
    state.drafts[state.selected] = $('prompt').value;
    if (!storage.write('drafts', state.drafts)) toast('草稿保存失败，请检查设备空间。');
    saveDraftModel();
  }
  function selectedProvider() { return state.bootstrap?.providers?.find(p => p.id === state.chat?.provider); }
  // 运行中补充怎样送达：Kimi 等可「立即发送」的会打断当前轮次马上发出；不能插话的 CLI 等本轮结束再送达。
  function followupHint() {
    const p = selectedProvider();
    if (p?.supports_send_now && p.default_send_now === false) {
      if (!alternateDelivery()) return '补充会在当前 CLI 轮次结束后送达…';
      return p.send_now_mode === 'interrupt' ? '补充默认排队；立即发送会打断当前轮次…' : '补充默认排队；立即发送会加入当前轮次…';
    }
    if (p?.supports_send_now && p?.send_now_mode === 'interrupt') return '补充会立即打断当前轮次并马上发送…';
    if (p?.supports_send_now && p.send_now_mode === 'steer') return alternateDelivery() ? '补充会在当前轮次中加入，可选排队…' : '补充会加入当前轮次…';
    if (p?.supports_send_now) return '补充会立即交给正在运行的 CLI…';
    if (p?.supports_steer === false) return '补充会在当前 CLI 轮次结束后送达…';
    return '补充或调整要求…';
  }
  // 运行中补充可带图片或文件：只限 CLI 来源且其接入能传图片（API 来源要等本轮结束）；回答提问时不带附件。
  function followupFiles() {
    const p = selectedProvider();
    return isRunning() && !state.run?.waiting && ['cli', 'cli_api'].includes(p?.kind) && p?.supports_images !== false;
  }
  function supportsInput() { const p = selectedProvider(); return typeof p?.supports_input === 'boolean' ? p.supports_input : !['cli', 'external_cli'].includes(p?.source_kind || p?.kind); }
  function isRunning() { return state.run?.status === 'running'; }
  function alternateDelivery() { return isRunning() && !state.run.waiting && supportsInput() && selectedProvider()?.supports_send_now && versionAtLeast(state.bootstrap?.remote_version, '1.8.0'); }
  function currentInputTarget() { return { run: isRunning() ? state.run.id : null, question: state.run?.waiting?.call_id || null }; }
  function draftMatchesTarget() {
    const bound = state.answerDrafts[state.selected], current = currentInputTarget();
    return bound ? bound.run === current.run && bound.question === current.question : !current.question;
  }
  function bindDraft() {
    if (!state.selected) return;
    if ($('prompt').value) state.answerDrafts[state.selected] = currentInputTarget();
    else delete state.answerDrafts[state.selected];
    storage.write('answerDrafts', state.answerDrafts);
  }
  function pendingRequest() { return Object.entries(state.requests).find(([key, value]) => value.chatId === state.selected && !['api/chats', 'api/quota'].includes(JSON.parse(key)[0])); }
  // 输入框随内容增高，最多约三分之一屏，之后在框内滚动。
  function fitPrompt() {
    const box = structuredQuestion() ? $('questionCustom') : $('prompt'); box.style.height = 'auto';
    box.style.height = Math.min(box.scrollHeight + 2, Math.round(innerHeight * 0.34)) + 'px';
  }
  function renderControls() {
    const desktop = isCodex();
    $('workspace').hidden = !state.token || state.view === 'settings'; $('welcome').hidden = !!state.token || state.view === 'settings'; $('settingsPage').hidden = state.view !== 'settings';
    $('connection').textContent = !state.token ? '未连接' : state.syncVisual ? '正在同步…' : state.connected ? '电脑已连接' : '未连接电脑 · 显示缓存';
    $('connection').dataset.state = !state.token ? 'off' : state.syncVisual ? 'sync' : state.connected ? 'on' : 'cache';
    if (unified) {
      $('connection').textContent = !state.token ? '未连接' : state.syncVisual ? '同步中' : state.connected ? '已连接' : '离线';
      $('chatMore').dataset.state = $('connection').dataset.state;
      if ($('remoteActions').open && ($('remoteActions').chatId !== state.selected || state.view === 'settings')) $('remoteActions').close();
    }
    $('sync').setAttribute('aria-busy', String(!!state.syncVisual));
    $('syncTime').textContent = state.lastSync ? `上次同步 ${date(state.lastSync)}${state.connected ? '' : ' · 缓存内容'}` : '尚未同步';
    $('sync').disabled = !state.token || state.syncVisual;
    $('newChat').disabled = !state.connected || state.busy;
    $('prompt').disabled = !state.chat || state.chat.origin === 'delegation';
    $('chatOptions').disabled = desktop || !state.chat || !state.chatReady || state.busy;
    $('chatMeta').disabled = $('chatOptions').disabled || !state.connected || isRunning() || state.chat.origin === 'delegation';
    $('chatMeta').setAttribute('aria-label', desktop ? $('chatMeta').textContent : '选择当前会话模型');
    $('chatMeta').classList.toggle('native-meta', desktop);
    renderDirectorState();
    if (picker && picker.dialog.open) $('modelPicker').disabled = state.busy || (picker.edit && (isRunning() || state.chat?.origin === 'delegation'));
    $('openFiles').disabled = desktop || !state.chat || !state.connected;
    $('chatOptions').hidden = $('openFiles').hidden = $('attach').hidden = desktop;
    $('moreCodex').hidden = !desktop || !state.chat?.has_more || codex.limit >= 100;
    $('moreCodex').disabled = !state.connected || !codexReady() || !!codex.detail;
    let sendLabel = desktop ? '排队发送' : '发送';
    if (isRunning()) {
      const provider = selectedProvider();
      if (state.run.waiting) sendLabel = state.run.waiting.kind === 'permission' ? '提交决定' : '回答';
      else if (!alternateDelivery()) sendLabel = '补充';
      else if (provider.default_send_now === false) sendLabel = '排队';
      else sendLabel = provider.send_now_mode === 'interrupt' ? '打断并发送' : '立即补充';
    }
    const q = structuredQuestion(), modelIssue = draftModelIssue();
    $('prompt').hidden = !!q; $('questionCustom').hidden = !q?.allowCustom;
    $('questionCustom').disabled = !!q?.submitted || state.busy || !!pendingRequest();
    if (q?.submitted) $('questionCustom').value = q.custom;
    $('composer').classList.toggle('answering-question',!!q);
    $('send').textContent = q?.multi && q.selected.length ? '提交 ' + q.selected.length + ' 项' : sendLabel;
    const pending = pendingRequest();
    $('openCodex').hidden = !desktop || state.chat?.can_open !== true || !(state.chat?.queue_count > 0);
    $('openCodex').disabled = !state.connected || !codexReady() || state.busy || !!pending;
    const files = draftFiles(), readyFiles = (!isRunning() || followupFiles()) && files.some(a => a.status === 'ready');
    const staleDraft = !q && !!$('prompt').value && !draftMatchesTarget();
    // Expose the visible conversation identity, never an API token or the session store.
    $('prompt').dataset.handoffId = state.chatReady && state.chat?.id === state.selected &&
      state.rendered === state.selected && (!desktop || codexReady()) ? state.selected : '';
    $('prompt').dataset.handoffReady = String(!!(state.connected && !state.busy && !pending && !isRunning() &&
      !state.run?.waiting && state.chat?.origin !== 'delegation' && !staleDraft && !state.chat?.archived && !files.length));
    $('send').disabled = !state.connected || !state.chatReady || !state.chat || (desktop && !codexReady()) || state.busy || !!pending || !!modelIssue || staleDraft || state.run?.waiting?.submitted || (q ? !q.selected.length && !q.custom.trim() : (!$('prompt').value.trim() && !readyFiles) || files.some(a => a.status === 'uploading')) || (isRunning() && !supportsInput()) || state.chat.origin === 'delegation';
    $('alternateDelivery').hidden = !alternateDelivery();
    $('alternateDelivery').textContent = selectedProvider()?.default_send_now === false ? '立即发送' : '排队';
    $('alternateDelivery').title = selectedProvider()?.default_send_now === false && selectedProvider()?.send_now_mode === 'interrupt' ? '打断当前轮次并立即发送' : $('alternateDelivery').textContent;
    $('alternateDelivery').disabled = $('send').disabled;
    for (const button of $('messages').querySelectorAll('.promote-input')) button.disabled = !state.connected || state.busy || !!pending || !!state.run?.waiting;
    $('attach').disabled = desktop || !state.chat || !state.connected || state.busy || (isRunning() && !followupFiles()) || state.chat.origin === 'delegation';
    $('attach').title = isRunning() ? (followupFiles() ? '给补充附加图片或文件' : state.run?.waiting ? '回答提问时不能附加文件' : '当前来源的运行中补充不能带附件，结束后再添加') : '添加文件或图片';
    $('stop').hidden = !isRunning(); $('stop').disabled = !state.connected || state.busy;
    $('logout').disabled = state.busy;
    $('pendingPanel').hidden = !pending || state.busy;
    $('pendingText').textContent = pending ? '上次提交待核对，请先同步查看。' : '';
    $('retryPending').disabled = !state.connected || state.busy || !!state.run?.replaying || (desktop && !codexReady());
    $('dismissPending').disabled = state.busy;
    // 平时不占空间；只有离线或不能补充时才提示。
    const hint = !state.token || !state.chat || !state.connected ? '' : isRunning() && !supportsInput() ? '此 CLI 不支持运行中补充，可先写草稿。' : state.chat.origin === 'delegation' ? '子任务会话只读。' : '';
    const queueCount = state.chat?.queue_count || 0;
    const desktopHint = codex.detailError || (queueCount ? '已排队 ' + queueCount + ' 条。若长时间未开始，请' + (state.chat.can_open ? '点「在电脑打开」。' : '在电脑 Codex 打开此会话。') : '');
    const draftHint = staleDraft ? (unified ? '任务或提问已变，草稿已保留。' : '运行或提问已变化。草稿已保留，点「用于当前输入」后再提交。') : hint || (desktop && state.connected ? desktopHint : '');
    $('composerHint').textContent = modelIssue || draftHint; $('composerHint').hidden = !modelIssue && !draftHint;
    $('rebindDraft').hidden = !staleDraft || !state.chatReady || !state.connected;
    $('effortSelect').disabled = !state.chat || !state.chatReady || state.busy || !state.connected;
    $('prompt').placeholder = desktop ? '下一轮发给电脑上的 Codex…' : isRunning() ? (state.run.waiting ? '输入你的回答…' : supportsInput() ? followupHint() : '下一轮消息草稿…') : '输入消息…';
    $('settingsConnectionState').textContent = !state.token ? '未配置口令' : state.syncVisual ? '连接中…' : state.connected ? '电脑已连接' : state.linkIssue?.title || '未连接';
    $('settingsSyncTime').textContent = state.lastSync ? date(state.lastSync) : '尚未同步';
    $('reconnect').disabled = !state.token || state.syncVisual;
    renderConnectionIssue();
    fitPrompt();
  }
  // 辅助工作（模型自己发起的测试、对比等）像子代理的对话一样不出现在会话列表、搜索和新建会话里；
  // 项目筛选菜单最后留一个「辅助工作…」入口，以防万一要翻看。
  const AUX_PICK = '__auxiliary__';
  const isAuxiliary = id => !!id && (state.bootstrap?.projects || []).some(p => p.id === id && p.kind === 'auxiliary');
  function projectCaption(project) {
    if (project?.kind !== 'auxiliary') return project?.name || project?.id || '';
    const owner = state.bootstrap?.projects?.find(p => p.id === project.parent_project_id);
    return (owner ? (owner.name || owner.id) + ' · ' : '') + '辅助 · ' + (project.name || project.id);
  }
  function projectOptions(select, { auxiliaryEntry = false } = {}) {
    const entries = (state.bootstrap?.projects || []).filter(p => !p.archived);
    for (const project of entries.filter(p => p.kind !== 'auxiliary')) select.add(new Option(project.name || project.id, project.id));
    const auxiliary = entries.filter(p => p.kind === 'auxiliary');
    if (!auxiliaryEntry || !auxiliary.length) return;
    const current = auxiliary.find(p => p.id === state.project);
    if (current) select.add(new Option(projectCaption(current), current.id));
    select.add(new Option('辅助工作…', AUX_PICK));
  }
  function renderProjects() {
    const filter = $('projectFilter'); filter.replaceChildren(new Option('全部项目', ''));
    projectOptions(filter, { auxiliaryEntry: true });
    filter.value = state.project;
    const source = $('archiveFilter');
    if (hasCodex() !== (source.options.length > 2)) {
      source.replaceChildren(new Option('当前', 'false'));
      if (hasCodex()) source.append(new Option('仅 Codex', 'codex'), new Option('仅 MW', 'mw'));
      source.add(new Option('已归档', 'true')); source.value = String(state.archived);
      source.classList.toggle('with-codex', hasCodex());
    }
  }
  function chooseProject(id) { state.project = id; state.limit = 40; state.generation++; renderProjects(); sync(); }
  function pickAuxiliary() {
    const auxiliary = (state.bootstrap?.projects || []).filter(p => !p.archived && p.kind === 'auxiliary');
    const dialog = element('dialog', 'aux-dialog'), list = element('div', 'aux-list');
    for (const project of auxiliary) {
      const item = element('button', 'aux-item'); item.type = 'button';
      const owner = state.bootstrap?.projects?.find(p => p.id === project.parent_project_id);
      item.append(element('strong', '', project.name || project.id), element('span', '', owner ? '属于 ' + (owner.name || owner.id) : '未指定主项目'));
      item.addEventListener('click', () => { dialog.close(); chooseProject(project.id); });
      list.append(item);
    }
    const close = element('button', 'secondary', '取消'); close.type = 'button'; close.addEventListener('click', () => dialog.close());
    dialog.append(element('h2', '', '辅助工作'), element('p', 'hint', '模型自己发起的测试、对比和探测对话，平时不出现在会话列表里。'), list, close);
    dialog.addEventListener('close', () => { popLayer('dialog'); dialog.remove(); renderProjects(); });
    document.body.append(dialog); dialog.showModal(); pushLayer('dialog');
  }
  function activeFor(id) { return state.active.find(r => r.id === id || r.chat_id === id); }
  function chatRow(chat) {
    const active = activeFor(chat.id);
    const button = element('button', 'chat-row' + (chat.id === state.selected ? ' selected' : '') + (active ? (active.waiting ? ' is-waiting' : ' is-active') : '')); button.type = 'button'; button.dataset.chatId = chat.id;
    button.append(element('strong', '', chat.title || '新对话'));
    if (active) button.append(element('span', 'status-pill ' + (active.waiting ? 'waiting' : 'running'), active.waiting ? '等你回答' : '执行中'));
    else { const time = element('time', '', listTime(chat.updated_at)); if (chat.updated_at) time.dateTime = chat.updated_at; button.append(time); }
    const project = state.bootstrap?.projects?.find(p => p.id === chat.project_id), meta = element('span', 'chat-meta');
    const projectName = project ? projectCaption(project) : chat.project_name;
    if (isCodex(chat.id)) meta.append(element('span', 'codex-tag', 'Codex'));
    if (projectName) meta.append(element('span', 'project-tag', projectName));
    if (chat.model) meta.append(element('span', '', chat.model));
    if (meta.childNodes.length) button.append(meta);
    if (chat.match && state.query) {
      const line = element('span', 'match'), text = String(chat.match.excerpt || ''), at = text.toLocaleLowerCase().indexOf(state.query.toLocaleLowerCase());
      line.append(element('b', '', chat.match.role === 'user' ? '你：' : 'MW：'));
      if (at < 0) line.append(text); else line.append(text.slice(0, at), element('mark', '', text.slice(at, at + state.query.length)), text.slice(at + state.query.length));
      button.append(line);
    }
    const draft = (state.drafts[chat.id] || '').trim();
    if (draft && chat.id !== state.selected) { const line = element('span', 'draft'); line.append(element('b', '', '草稿 '), document.createTextNode(draft.replace(/\s+/g, ' ').slice(0, 80))); button.append(line); }
    button.setAttribute('aria-label', [chat.title || '新对话', isCodex(chat.id) ? '桌面 Codex' : '', active ? (active.waiting ? '等你回答' : '正在执行') : '', projectName, draft ? '有草稿' : ''].filter(Boolean).join('，'));
    button.addEventListener('click', () => { state.reveal = chat.match && state.query ? { chat: chat.id, message: chat.match.message_id } : null; chooseChat(chat.id); });
    return button;
  }
  function renderList() {
    const list = $('chatList'); list.replaceChildren();
    const onlyCodex = $('archiveFilter').value === 'codex', includeCodex = listCodex();
    const nativeRows = includeCodex && codex.filter === codexFilter() ? codex.rows : [];
    let rows = onlyCodex ? [] : state.chats;
    if (state.project && state.query && isAuxiliary(state.project)) rows = rows.filter(c => (c.title || '').toLocaleLowerCase().includes(state.query.toLocaleLowerCase()));
    if (nativeRows.length) {
      rows = [...rows, ...nativeRows].sort((a,b) => (Date.parse(b.updated_at) || 0) - (Date.parse(a.updated_at) || 0));
    }
    // 执行中/等回答的会话置顶，其余按日期分组。
    const running = rows.filter(c => activeFor(c.id)), rest = rows.filter(c => !activeFor(c.id));
    if (running.length) { list.append(element('p', 'chat-group-label', '进行中')); for (const chat of running) list.append(chatRow(chat)); }
    let bucket = '';
    const visibleRows = nativeRows.length && usesRecentListing() ? rest.slice(0, Math.max(0, state.limit - running.length)) : rest;
    for (const chat of visibleRows) {
      const next = dayBucket(chat.updated_at);
      if (next !== bucket && (running.length || bucket || next !== '今天')) list.append(element('p', 'chat-group-label', next));
      bucket = next; list.append(chatRow(chat));
    }
    if (!rows.length) {
      if ((state.syncing && !state.lastSync) || (includeCodex && codex.loading && !codex.listError)) list.append(skeletonList(5));
      else if (onlyCodex) list.append(emptyBlock(codex.listError || (state.query ? '没有匹配的 Codex 会话' : '没有桌面 Codex 会话'), codex.listError ? '请稍后同步。' : '在电脑 Codex 中开始对话后，回到这里同步。'));
      else if (state.query) list.append(emptyBlock('没有匹配的会话。', '尝试更换搜索关键词或清除项目筛选。', 'search'));
      else if (state.connected) list.append(emptyBlock('暂无会话', '点顶部的 ＋ 新建会话。', 'chat'));
      else list.append(emptyBlock('暂无缓存', '', 'sync'));
    }
    if (includeCodex && codex.listError && !onlyCodex) list.append(element('p', 'hint', codex.listError));
    $('moreChats').hidden = !(visibleRows.length < rest.length || (!onlyCodex && usesRecentListing() && state.next != null) || (includeCodex && codex.more));
    const waiting = state.active.filter(r => r.waiting).length;
    document.title = (waiting ? '(' + waiting + ') ' : '') + 'MW 遥控';
  }
  // Incoming JSON is freshly parsed even on idle polls. Reuse matching data so an open
  // receipt or a long Markdown answer is painted only when the server changes it.
  function sameData(a, b) {
    if (a === b) return true;
    if (!a || !b || typeof a !== 'object' || typeof b !== 'object' || Array.isArray(a) !== Array.isArray(b)) return false;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every(key => Object.hasOwn(b,key) && sameData(a[key],b[key]));
  }
  function reuseChat(incoming) {
    const previous = state.chat;
    if (previous === incoming) return previous;
    if (!incoming || previous?.id !== incoming.id || !previous.messages || !incoming.messages) return incoming;
    const old = new Map(previous.messages.map(m => [m.id,m]));
    incoming.messages = incoming.messages.map(m => old.has(m.id) && sameData(old.get(m.id),m) ? old.get(m.id) : m);
    return sameData(previous,incoming) ? previous : incoming;
  }
  function messageNode(message) {
    const node = element('article','message ' + (message.role === 'user' ? 'user' : 'assistant'));
    if (message.id) node.dataset.messageId = message.id;
    const head = element('div','message-header'), copy = element('button','copy');
    copy.type = 'button'; copy.append(icon('copy')); copy.setAttribute('aria-label','复制消息'); copy.title = '复制';
    copy.onclick = () => copyText(node._text);
    head.append(element('strong',''),element('time','',date(message.created_at)),copy);
    node.append(head,element('div','message-content'));
    return node;
  }
  function renderNotes(node, tools, liveRun) {
    const notes = window.MWReceipts?.runNotes(tools) || [];
    let box = node.querySelector(':scope > .interaction-notes');
    if (!notes.length) { box?.remove(); return; }
    if (!box) {
      box = element('div','interaction-notes'); box.setAttribute('aria-label','进度与交互记录');
      const after = node.querySelector(':scope > .process-details') || node.querySelector(':scope > .message-header');
      if (after) after.after(box); else node.prepend(box);
    }
    const previous = box._notes || new Map(), next = new Map();
    notes.forEach((note,i) => {
      const key = note.inputId || note.kind + '-' + i, cached = previous.get(key);
      if (cached && cached.run === liveRun && sameData(cached.note,note)) {
        if (box.children[i] !== cached.row) box.insertBefore(cached.row,box.children[i] || null);
        next.set(key,cached); return;
      }
      const row = element('div','interaction-note');
      if (note.kind === 'progress') {
        row.append(element('strong','',note.args.summary));
        if (note.args.next) row.append(element('p','','下一步：' + note.args.next));
      } else if (note.kind === 'ask') {
        row.append(element('strong','',note.permission ? '权限决定' : '提问与回答'),element('p','',note.question));
        appendQuestionFiles(row,note,liveRun?.id,'all');
        row.append(element('p','',note.skipped ? '已跳过' : note.answer || (note.status === 'cancelled' ? '已停止' : '未记录回答')));
      } else {
        row.append(element('strong','',note.status === 'complete' ? '补充 · CLI 已接收' : note.status === 'cancelled' ? '补充 · 未送达' : note.sendNow ? '补充 · 等待 CLI 接收' : '补充 · 已排队'));
        if (note.text) row.append(element('p','',note.text));
        for (const file of note.files || []) row.append(element('span','file-badge',file.name || '附件'));
        if (liveRun && note.status === 'queued' && !note.sendNow && selectedProvider()?.supports_send_now && versionAtLeast(state.bootstrap?.remote_version,'1.8.0')) {
          const promote = element('button','promote-input',selectedProvider().send_now_mode === 'interrupt' ? '打断并发送' : '立即发送'); promote.type = 'button';
          promote.title = selectedProvider().send_now_mode === 'interrupt' ? '打断当前轮次并发送这条补充' : '将这条补充加入当前轮次';
          promote.onclick = () => promoteNote(liveRun,note.inputId); row.append(promote);
        }
      }
      if (cached) cached.row.replaceWith(row);
      if (box.children[i] !== row) box.insertBefore(row,box.children[i] || null);
      next.set(key,{note,row,run:liveRun});
    });
    for (const [key,item] of previous) if (!next.has(key)) item.row.remove();
    box._notes = next;
  }
  function messageAuthor(message) {
    if (isCodex()) {
      if (message.role === 'user') return message.status === 'queued' ? '你 · 已排队' : '你';
      if (message.role === 'assistant') return message.phase === 'commentary' ? 'Codex · 进度' : 'Codex';
    }
    if (message.role !== 'assistant') return message.role === 'user' ? '你' : '系统';
    const fallback = message.status === 'pending' ? state.chat : null;
    const provider = message.provider || fallback?.provider, model = message.model || fallback?.model;
    const source = state.bootstrap?.providers?.find(item => item.id === provider);
    return [providerName(source) || provider,model].filter(Boolean).join(' · ') || 'MW';
  }
  function publicSegments(saved, liveRun) {
    const segments = new Map();
    (saved || []).forEach((s,i) => {
      const thought = s.kind === 'thought';
      if ((!s.kind || s.kind === 'text' || thought) && typeof s.text === 'string' && (s.text.trim() || thought && Number.isInteger(s.elapsed_ms))) segments.set(s.seq ?? i+1,s);
    });
    // A replay can fill in ownership absent from an older persisted segment.
    for (const [seq,s] of liveRun?.process || []) segments.set(seq,{...s,...segments.get(seq)});
    return segments;
  }
  function renderProcess(node, segments) {
    let details = node.querySelector(':scope > .process-details');
    if (!segments.size) { details?.remove(); return; }
    if (!details) {
      details = element('details','process-details');
      details.append(element('summary'),element('div','process-log'));
      const header = node.querySelector(':scope > .message-header');
      if (header) header.after(details); else node.prepend(details);
    }
    const rows = [...segments].sort(([a],[b]) => a-b), thoughts = rows.filter(([,s]) => s.kind === 'thought').length;
    details.querySelector('summary').textContent = '工作过程 · ' + (rows.length - thoughts) + ' 段' + (thoughts ? ' · 思考 ' + thoughts + ' 次' : '') + (rows.some(([,s])=>s.saved === false) ? ' · 部分未保存' : '');
    const log = details.querySelector('.process-log'), previous = log._rows || new Map(), next = new Map();
    rows.forEach(([seq,s],i) => {
      const kind = s.kind === 'thought' ? (s.text.trim() ? 'thought' : 'silent') : 'text';
      let row = previous.get(seq);
      if (row && row._kind !== kind) { row.remove(); row = null; }
      if (!row) {
        // A thought is the CLI's own reasoning summary: a folded "思考了 N 秒" row; without text only the duration.
        row = element(kind === 'thought' ? 'details' : 'div','process-segment' + (kind === 'text' ? '' : ' process-thought' + (kind === 'silent' ? ' process-thought-silent' : '')));
        row._kind = kind;
      }
      if (kind !== 'text' && row._elapsed !== s.elapsed_ms) row._text = null;
      if (row._text !== s.text) {
        const label = Number.isInteger(s.elapsed_ms) && s.elapsed_ms > 0 ? '思考了 ' + durationText(s.elapsed_ms) : '思考过程';
        const body = element('div','process-text');
        if (kind !== 'silent') { if (window.MWMarkdown?.render) window.MWMarkdown.render(body,s.text); else body.textContent = s.text; }
        if (kind === 'thought') row.replaceChildren(element('summary','process-thought-summary',label),body);
        else if (kind === 'silent') row.replaceChildren(element('span','process-thought-summary',label));
        else row.replaceChildren(body);
        row._text = s.text; row._elapsed = s.elapsed_ms;
      }
      if (log.children[i] !== row) log.insertBefore(row,log.children[i] || null);
      next.set(seq,row);
    });
    for (const [seq,row] of previous) if (!next.has(seq)) row.remove();
    log._rows = next;
  }
  function durationText(ms) {
    const seconds = ms / 1000;
    if (seconds < 10) return seconds.toFixed(1) + ' 秒';
    const s = Math.floor(seconds); if (s < 60) return s + ' 秒';
    const m = Math.floor(s / 60); return m < 60 ? m + ' 分 ' + (s % 60) + ' 秒' : Math.floor(m / 60) + ' 小时 ' + (m % 60) + ' 分';
  }
  // Live work is shown open, like the CLI apps, and folds once the reply ends; a section the user
  // tapped open or shut keeps that choice.
  function autoOpen(details, live) {
    if (!details) return;
    const summary = details.querySelector(':scope > summary');
    if (summary && !summary._auto) { summary._auto = true; summary.addEventListener('click', () => { details._userToggled = true; }); }
    if (!details._userToggled && details.open !== live) details.open = live;
  }
  const agentPrefix = /^子代理 ([^\r\n]{1,240})\r?\n\r?\n/;
  function agentLaunch(tool) {
    const receipts = window.MWReceipts, kind = receipts?.toolKind(tool);
    if (kind === 'subAgentActivity') return receipts.toolArgs(tool)?.activity === 'started';
    if (kind === 'collabAgentToolCall') return receipts.toolArgs(tool)?.tool === 'spawnAgent';
    return ['Agent','Task','subagent','subagent_fork'].includes(kind) ||
      Boolean(tool.target_agent_id && !tool.agent_id && kind !== 'delegate_task');
  }
  function splitAgentWork(tools, segments) {
    const main = {tools:[],segments:new Map()}, groups = new Map();
    const launches = new Map(), ids = new Map(), labels = new Map();
    function bind(map, value, key) {
      if (value) map.set(value,map.has(value) && map.get(value) !== key ? null : key);
    }
    function group(key, label) {
      if (!groups.has(key)) groups.set(key,{label,tools:[],segments:new Map()});
      const row = groups.get(key);
      if (!row.label && label) row.label = label;
      return row;
    }
    for (const t of tools) {
      if (!t.call_id || !agentLaunch(t)) continue;
      const label = t.target_agent_label || window.MWReceipts?.toolArgs(t)?.agent;
      const key = 'call:' + t.call_id;
      launches.set(t.call_id,key); bind(ids,t.target_agent_id,key); bind(labels,label,key);
      group(key,label);
    }
    // Match the explicit launch first. Labels alone are only useful when unique.
    for (const item of [...tools,...segments.values()]) {
      const key = launches.get(item.parent_call_id);
      if (key) bind(ids,item.agent_id,key);
    }
    const byId = item => launches.get(item.parent_call_id) || ids.get(item.agent_id) ||
      (item.agent_id && 'agent:' + item.agent_id);
    function owner(item, label = item.agent_label) {
      const key = byId(item) || labels.get(label) || (item.parent_call_id ? 'parent:' + item.parent_call_id : 'legacy:' + label);
      return group(key,label);
    }
    for (const t of tools) {
      let row = main;
      if (launches.has(t.call_id)) row = groups.get(launches.get(t.call_id));
      else if (t.agent_id || t.agent_label || launches.has(t.parent_call_id)) row = owner(t);
      else if (window.MWReceipts?.toolKind(t) === 'subAgentActivity') {
        row = owner({agent_id:t.target_agent_id},t.target_agent_label || window.MWReceipts.toolArgs(t)?.agent);
      }
      row.tools.push(t);
    }
    for (const item of [...tools,...segments.values()]) {
      const key = byId(item);
      if (key) bind(labels,item.agent_label,key);
    }
    for (const [seq,s] of segments) {
      const prefix = agentPrefix.exec(s.text);
      const label = s.agent_label || prefix?.[1];
      const row = label || s.agent_id || s.parent_call_id ? owner(s,label) : main;
      row.segments.set(seq,prefix ? {...s,text:s.text.slice(prefix[0].length)} : s);
    }
    return {main,groups};
  }
  // Keep full output only in the current receipt's DOM, outside the chat cache.
  function offerToolDetail(entry) {
    if (!entry.open) return;
    const body = entry.querySelector(':scope > .tool-entry-body'), ref = entry._tool?.remote_detail;
    if (!body) return;
    const old = body.querySelector(':scope > .remote-tool-detail');
    if (old && old._ref === ref) return;
    old?.remove();
    if (!ref || typeof ref !== 'string') return;
    const box = element('div','remote-tool-detail'), button = element('button','','加载完整记录');
    box._ref = ref; button.type = 'button'; box.append(button); body.prepend(box);
    let expired = false;
    button.addEventListener('click',async () => {
      const token = state.token;
      const current = () => token && state.token === token && box.isConnected && entry._tool?.remote_detail === ref;
      if (!current() || button.disabled) return;
      if (expired) { syncedChat = null; sync(true,{visual:true}); return; }
      button.disabled = true; button.textContent = '加载中…';
      try {
        const {tool} = await api('api/tool?' + new URLSearchParams({ref}));
        if (!current()) return;
        if (!tool || typeof tool !== 'object' || (tool.call_id && entry._tool.call_id && tool.call_id !== entry._tool.call_id))
          throw new Error('记录已变更');
        const full = element('details','tool-value'); full.open = true;
        full.append(element('summary','','完整记录'),element('pre','tool-result',window.MWReceipts.toolText(tool)));
        box.replaceChildren(full);
      } catch (error) {
        if (!current()) return;
        expired = [404,410].includes(error.status);
        button.textContent = expired ? '记录已过期，刷新会话' : errorText(error) + ' · 重试';
        button.disabled = false;
      }
    });
  }
  function renderWork(node, work, liveRun, expanded) {
    renderProcess(node,work.segments);
    renderNotes(node,work.tools,liveRun);
    let log = node.querySelector(':scope > .tool-details');
    if (!work.tools.length) log?.remove();
    else if (window.MWReceipts) {
      // The shared renderer finds its first descendant log. Keep a newly
      // arriving main call separate from any child the reader already opened.
      if (log) window.MWReceipts.renderTools(node,work.tools);
      else {
        const host = element('div');
        window.MWReceipts.renderTools(host,work.tools);
        log = host.firstElementChild;
        node.insertBefore(log,node.querySelector(':scope > .agent-groups, :scope > .message-content'));
        log.addEventListener('toggle',event => {
          const entry = event.target;
          // Install at the target after the shared renderer's lazy body fill.
          if (entry.matches('.tool-entry') && entry.open)
            entry.addEventListener('toggle',() => offerToolDetail(entry),{once:true});
        },true);
      }
      log.querySelectorAll('.tool-entry[open]').forEach(offerToolDetail);
      autoOpen(log,expanded);
    }
    autoOpen(node.querySelector(':scope > .process-details'),expanded);
  }
  function renderAgentWork(node, groups) {
    let panel = node.querySelector(':scope > .agent-groups');
    if (!groups.size) { panel?.remove(); return; }
    function paint(row) {
      if (!row.open || !panel.open) return;
      renderWork(row.lastElementChild,row._data,null,true);
      for (const title of row.querySelectorAll('.tool-entry-heading > strong[title="codex_subAgentActivity"]')) {
        const tool = title.closest('.tool-entry')._tool;
        const activity = window.MWReceipts.toolArgs(tool)?.activity;
        const label = activity === 'started' ? '启动子代理' : activity === 'interacted' ? '协作消息' : '子代理动态';
        if (title.textContent !== label) title.textContent = label;
      }
    }
    if (!panel) {
      panel = element('details','agent-groups'); panel._rows = new Map();
      panel.append(element('summary'));
      panel.addEventListener('toggle',() => { if (panel.open) for (const row of panel._rows.values()) paint(row); });
      panel.addEventListener('toggle',() => {
        if (panel._frame) return;
        panel._frame = requestAnimationFrame(() => {
          panel._frame = 0;
          if (panel.isConnected) { updateJump(); renderRail(); }
        });
      },true);
      node.insertBefore(panel,node.querySelector(':scope > .message-content'));
    }
    for (const [key,row] of panel._rows) if (!groups.has(key)) { row.remove(); panel._rows.delete(key); }
    const counts = (calls,parts,bad,active) => [
      calls && calls + ' 条调用',parts && parts + ' 段过程',bad && bad + ' 次失败',active && '进行中'
    ].filter(Boolean).join(' · ');
    let n = 0, calls = 0, parts = 0, bad = 0;
    for (const [key,data] of groups) {
      let row = panel._rows.get(key);
      if (!row) {
        row = element('details','agent-row');
        const heading = element('summary');
        heading.append(element('strong','agent-name'),element('span','agent-counts'));
        row.append(heading,element('div','agent-pane'));
        row.addEventListener('toggle',() => paint(row));
        panel.append(row); panel._rows.set(key,row);
      }
      row._data = data;
      const failures = data.tools.filter(t => t.status === 'error').length;
      const active = data.tools.some(t => t.status === 'running' || t.status === 'waiting');
      n++; calls += data.tools.length; parts += data.segments.size; bad += failures;
      const name = data.label || '子代理 ' + n, summary = counts(data.tools.length,data.segments.size,failures,active);
      const heading = row.firstElementChild;
      if (heading.firstChild.textContent !== name) heading.firstChild.textContent = name;
      if (heading.lastChild.textContent !== summary) heading.lastChild.textContent = summary;
      row.classList.toggle('has-failures',!!failures);
      paint(row);
    }
    const summary = '子代理 ' + n + ' 组 · ' + counts(calls,parts,bad);
    if (panel.firstChild.textContent !== summary) panel.firstChild.textContent = summary;
  }
  function paintMessage(node, message, liveRun) {
    node.dataset.handoffRole = message.role === 'user' ? 'user' :
      message.role === 'assistant' && message.phase !== 'commentary' && !liveRun &&
      !['pending','error','cancelled','failed'].includes(message.status) ? 'assistant' : '';
    const pending = message.status === 'pending', hasProcess = liveRun?.process.size || message.process?.length;
    const text = (liveRun && (liveRun.output + liveRun.draft)) || message.content || (pending && !hasProcess ? '正在处理…' : '');
    const author = messageAuthor(message);
    if (node._message === message && node._text === text && node._toolRevision === liveRun?.toolRevision &&
        node._processRevision === liveRun?.processRevision && node._author === author && node._run === liveRun) return false;
    if (node._author !== author) { const label = node.querySelector('.message-header strong'); label.textContent = label.title = author; node._author = author; }
    if (node._text !== text) {
      node._text = text; node.querySelector('.copy').hidden = !text;
      const content = node.querySelector('.message-content');
      if (window.MWMarkdown?.render) window.MWMarkdown.render(content,text); else content.textContent = text;
      if (isCodex()) for (const ref of content.querySelectorAll('.file-reference')) ref.classList.remove('file-reference');
    }
    if (message !== node._message) {
      for (const cls of ['message-files','message-status','usage-summary']) node.querySelector('.' + cls)?.remove();
      if (message.attachments?.length) { const box = element('div','message-files'); for (const a of message.attachments) box.append(element('span','',(a.kind === 'image' ? '🖼 ' : '📄 ') + (a.name || '附件'))); node.append(box); }
      if (['error','cancelled'].includes(message.status)) node.append(element('p','message-status',labels[message.status]));
      if (message.usage) node.append(element('p','hint usage-summary',usageSummary(message.usage)));
    }
    if (node._run !== liveRun || node._processRevision !== liveRun?.processRevision || !sameData(node._message?.process,message.process) ||
        node._toolRevision !== liveRun?.toolRevision || !sameData(node._message?.tools,message.tools)) {
      // The event cursor contains the current run. Persisted rows also cover receipts
      // recorded independently (e.g. a command finishing while a chat is reopened).
      const tools = [...(message.tools || [])];
      if (liveRun?.tools.length) {
        const positions = new Map(tools.map((t,i) => [t.call_id,i]));
        for (const t of liveRun.tools) {
          if (t.call_id && positions.has(t.call_id)) {
            const i = positions.get(t.call_id);
            tools[i] = {...tools[i],...t};
          }
          else tools.push(t);
        }
      }
      const {main,groups} = splitAgentWork(tools,publicSegments(message.process,liveRun));
      renderWork(node,main,liveRun,Boolean(liveRun));
      renderAgentWork(node,groups);
    }
    node._message = message; node._toolRevision = liveRun?.toolRevision; node._processRevision = liveRun?.processRevision; node._run = liveRun;
    return true;
  }
  const liveMessage = {role:'assistant',status:'pending'};
  function renderChat(forceScroll = false) {
    const chat = state.chat; refreshEffort();
    $('chatTitle').textContent = chat?.title || '选择一个会话';
    const project = state.bootstrap?.projects?.find(p => p.id === chat?.project_id);
    const team = teamSelection(chat);
    const model = chat && (team ? teamLabel(team) : modelTitle(state.bootstrap?.providers?.find(p => p.id === chat.provider),chat.model));
    const meta = isCodex() ? ['桌面 Codex', project?.name || chat?.project_name, chat?.model]
      : (unified ? [model, project?.name] : [project?.name, model]).concat(chat?.archived ? '已归档' : '');
    $('chatMeta').textContent = chat ? meta.filter(Boolean).join(' · ') : '由电脑上的 MW 执行';
    const messages = chat?.messages || [], active = isRunning() ? state.run : null;
    const pending = active && messages.findLast(m => m.role === 'assistant' && m.status === 'pending');
    const live = active && !pending && (active.output || active.draft || active.tools.length || active.process.size);
    const list = live ? [...messages,liveMessage] : messages;
    const area = $('messages'), nearEnd = area.scrollHeight - area.scrollTop - area.clientHeight < 150, previousTop = area.scrollTop;
    const oldSelection = getSelection();
    if (!forceScroll && oldSelection && !oldSelection.isCollapsed && area.contains(oldSelection.anchorNode)) { renderRun(); renderControls(); return; }
    const changedChat = state.rendered !== (chat?.id || '__none__');
    const rows = changedChat ? new Map() : area._rows || new Map(), next = new Map();
    let changed = changedChat;
    if (!list.length) {
      const empty = isCodex() ? (codex.detailError || state.chatReady ? 'desktop' : 'loading') : !chat ? 'select' : !state.chatReady && state.syncing ? 'loading' : 'start';
      if (changedChat || area._empty !== empty) {
        area.replaceChildren(empty === 'select' ? emptyBlock('选择已有会话，或新建会话。','会话与运行状态保存在电脑上的模型工作台。','chat') : empty === 'loading' ? skeletonMessages() : empty === 'desktop' ? emptyBlock('暂无可显示的 Codex 消息', '同步后可查看电脑上已保存的对话。') : emptyBlock('发送一条消息开始工作。','可在下方输入消息，或附加本机文件与图片。','chat')); changed = true;
      }
      area._empty = empty;
    } else {
      if (changedChat || area._empty) { area.replaceChildren(); area._empty = ''; }
      list.forEach((message,i) => {
        const key = message.id || (message === liveMessage ? '__live__' : 'index-' + i);
        const provisional = message === pending || (!active && i === list.length - 1 && message.role === 'assistant') ? rows.get('__live__') : null;
        const node = rows.get(key) || provisional || messageNode(message);
        if (node === provisional && message.id) {
          node.dataset.messageId = message.id; node.querySelector('time').textContent = date(message.created_at); rows.delete('__live__');
        }
        if (paintMessage(node,message,active && (message === pending || message === liveMessage) ? active : null)) changed = true;
        if (area.children[i] !== node) { area.insertBefore(node,area.children[i] || null); changed = true; }
        next.set(key,node);
      });
      for (const [key,node] of rows) if (!next.has(key)) { node.remove(); changed = true; }
    }
    area._rows = next; state.rendered = chat?.id || '__none__';
    if (changed || forceScroll || state.reveal) {
      const hit = state.reveal?.chat === chat?.id && state.view !== 'settings' ? [...area.querySelectorAll('.message')].find(n => n.dataset.messageId === state.reveal.message) : null;
      if (hit) { state.reveal = null; hit.scrollIntoView({ block: 'center' }); hit.classList.add('search-hit'); setTimeout(() => hit.classList.remove('search-hit'), 2600); state.newContent = false; }
      else if (state.view === 'settings') area.scrollTop = state.messageScroll;
      else if (forceScroll || nearEnd) { area.scrollTop = area.scrollHeight; state.newContent = false; stickToEnd(); }
      else { area.scrollTop = previousTop; if (!changedChat) state.newContent = true; }
      updateJump(); renderRail();
    }
    renderRun(); renderControls();
  }
  // 公式字体、代码块晚一步排版会撑高内容；在下一帧和字体就绪后再贴底一次。
  function stickToEnd() {
    const area = $('messages'), stick = () => { if (state.view !== 'settings' && area.scrollHeight - area.scrollTop - area.clientHeight < 400) area.scrollTop = area.scrollHeight; updateJump(); };
    requestAnimationFrame(stick); document.fonts?.ready?.then(() => { stick(); renderRail(); }).catch(() => {});
  }

  // 轮次跳转条：每条你的消息一个刻度，按它在对话中的位置排布；滑动时浮现，可点按或拖动跳转。
  let railTimer = 0, railDragging = false, railActive = -1;
  function railNodes() { return [...$('messages').querySelectorAll('.message.user')]; }
  function railText(node, index) {
    const text = (node.querySelector('.message-content')?.textContent || '').replace(/\s+/g, ' ').trim() || '（空消息）';
    return { index: index + 1, text: text.length > 60 ? text.slice(0, 60) + '…' : text };
  }
  function renderRail() {
    const rail = $('chatRail'), area = $('messages'), nodes = railNodes(); rail.replaceChildren();
    rail.hidden = nodes.length < 2 || !state.chat; if (rail.hidden) { $('railTip').hidden = true; return; }
    const height = Math.max(area.scrollHeight, 1);
    nodes.forEach((node, i) => {
      const tick = element('button', 'rail-tick'), info = railText(node, i); tick.type = 'button'; tick.dataset.index = String(i);
      tick.style.top = Math.min(100, (node.offsetTop / height) * 100).toFixed(2) + '%';
      tick.setAttribute('aria-label', '跳到第 ' + info.index + ' 轮：' + info.text);
      tick.addEventListener('click', () => { jumpTurn(i); showRailTip(i); hideRailSoon(); });
      rail.append(tick);
    });
    railActive = -1; updateRail();
  }
  function jumpTurn(index) {
    const node = railNodes()[index], area = $('messages'); if (!node) return;
    area.scrollTop = Math.max(0, node.offsetTop - 12);
    node.classList.remove('rail-flash'); void node.offsetWidth; node.classList.add('rail-flash');
  }
  function showRailTip(index) {
    const node = railNodes()[index], tick = $('chatRail').children[index], tip = $('railTip'); if (!node || !tick) return;
    const info = railText(node, index); tip.replaceChildren(element('b', '', info.index + '/' + railNodes().length), document.createTextNode(info.text));
    tip.style.top = (tick.offsetTop + $('chatRail').offsetTop) + 'px'; tip.hidden = false;
  }
  function updateRail() {
    const rail = $('chatRail'); if (rail.hidden) return;
    const area = $('messages'), edge = area.scrollTop + area.clientHeight / 3; let active = 0;
    railNodes().forEach((node, i) => { if (node.offsetTop <= edge) active = i; });
    if (active === railActive) return; railActive = active;
    [...rail.children].forEach((tick, i) => { tick.classList.toggle('active', i === active); if (i === active) tick.setAttribute('aria-current', 'true'); else tick.removeAttribute('aria-current'); });
  }
  function showRail() { const rail = $('chatRail'); if (rail.hidden) return; rail.classList.add('visible'); hideRailSoon(); }
  function hideRailSoon() { clearTimeout(railTimer); railTimer = setTimeout(() => { if (railDragging) return; $('chatRail').classList.remove('visible'); $('railTip').hidden = true; }, 1800); }
  function railPick(event) {
    const rail = $('chatRail'), box = rail.getBoundingClientRect(), y = event.clientY - box.top; let best = -1, distance = Infinity;
    [...rail.children].forEach((tick, i) => { const d = Math.abs(tick.offsetTop - y); if (d < distance) { distance = d; best = i; } });
    return best;
  }
  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); toast('已复制'); buzz(10); }
    catch { notice('复制不可用，可长按选择消息。'); }
  }
  // 往上翻看历史时显示「回到最新」；有新内容到达时高亮。
  function updateJump() {
    const area = $('messages'), away = area.scrollHeight - area.scrollTop - area.clientHeight > 240;
    if (!away) state.newContent = false;
    $('jumpLatest').hidden = !away || !state.chat; $('jumpLatest').classList.toggle('has-new', !!state.newContent);
    $('jumpLabel').textContent = state.newContent ? '有新内容' : '回到最新';
  }
  const answerKey = (chatId,runId,callId) => JSON.stringify([chatId,runId,callId]);
  function forgetAnswer(key) {
    if (!Object.hasOwn(state.questionAnswers,key)) return;
    delete state.questionAnswers[key]; storage.write('questionAnswers',state.questionAnswers);
  }
  function structuredQuestion() {
    const q = state.run?.waiting;
    return isRunning() && q?.structured ? q : null;
  }
  function scheduleAnswerSave(q) {
    const token = state.token, run = state.run;
    clearTimeout(q.saveTimer);
    q.saveTimer = setTimeout(() => {
      const save = async () => {
        if (token !== state.token || q !== structuredQuestion() || q.submitted || !q.dirty) return;
        if (!state.connected || run.replaying) { q.retryOnSync = true; return; }
        const editing = q.dirty;
        try {
          await api('api/question/draft',{run_id:run.id,question_id:q.call_id,selections:q.selected,custom:q.custom});
          if (q.dirty === editing) {
            q.dirty = null;
            if (state.questionAnswers[q.key] === editing) {
              editing.unsynced = false;
              storage.write('questionAnswers',state.questionAnswers);
            }
          }
        } catch {
          if (q === structuredQuestion() && !q.submitted && !q.warned) {
            q.warned = q.retryOnSync = true; toast('回答暂存在手机，连接恢复后可继续。');
          }
        }
      };
      q.saving = (q.saving || Promise.resolve()).then(save,save);
    },240);
  }
  function updateAnswer(q) {
    if (q !== structuredQuestion() || q.submitted) return;
    q.dirty = state.questionAnswers[q.key] = {selected:q.selected,custom:q.custom,unsynced:true};
    scheduleAnswerSave(q);
    if (!storage.write('questionAnswers',state.questionAnswers)) toast('选项保存失败，请检查设备空间。');
    renderControls(); renderRun();
  }
  function makeWaiting(run,tool) {
    const args = tool.arguments || {}, key = answerKey(state.selected,run.id,tool.call_id);
    const q = {call_id:tool.call_id,question:args.question || '模型在等你回答',
      options:Array.isArray(args.options) ? args.options.filter(s => typeof s === 'string') : [],
      kind:args.interaction_kind, question_files:args.question_files, option_details:args.option_details, key,
      agent:tool.agent_id || tool.agent_label ? window.MWReceipts.cliAgentOwner(tool) : '',
      submitted:[...run.inputs.values()].some(n=>n.kind==='answer' && n.question_id===tool.call_id)};
    if (q.kind !== 'permission' && versionAtLeast(state.bootstrap?.remote_version,'1.11.0') && versionAtLeast(state.bootstrap?.version,'0.7.3') &&
        ['multi_select','allow_custom','required'].some(k=>typeof args[k]==='boolean')) {
      const remote = run.initialDraft?.question_id === tool.call_id ? run.initialDraft : null;
      const local = state.questionAnswers[key];
      const old = local?.unsynced || !remote ? local : {selected:remote.selections,custom:remote.custom};
      if (local?.unsynced) { q.dirty = local; q.retryOnSync = true; }
      q.structured = true; q.multi = args.multi_select === true; q.optional = args.required === false;
      q.allowCustom = args.allow_custom !== false;
      q.selected = q.options.filter(label=>Array.isArray(old?.selected) && old.selected.includes(label));
      q.custom = q.allowCustom && typeof old?.custom === 'string' ? old.custom : '';
      if (!q.multi) q.selected = q.custom.trim() ? [] : q.selected.slice(0,1);
    }
    return q;
  }
  function appendQuestionFiles(parent,q,runId,index) {
    if (!q.call_id || !Array.isArray(q.question_files) || !versionAtLeast(state.bootstrap?.remote_version,'1.11.0')) return;
    const id = state.selected;
    for (const file of q.question_files) {
      if (!file?.path || (index !== 'all' && file.option_index !== index)) continue;
      const button = element('button','question-file',(file.image ? '看图 · ' : '查看 · ') + (file.name || file.path));
      button.type = 'button'; button.title = file.path;
      button.onclick = () => { if (state.selected === id) openFile(file.path, {question_id:q.call_id,...(runId ? {run_id:runId} : {})}); };
      parent.append(button);
    }
  }
  function renderRun() {
    $('runPanel').hidden = !state.run;
    $('runStatus').textContent = state.run?.statusText || labels[state.run?.status] || '';
    const run = state.run, waiting = run?.waiting; $('question').hidden = !waiting; $('question').textContent = waiting?.question || '';
    if (waiting) {
      const label = waiting.submitted ? '已提交，等待 CLI 接收' : waiting.kind === 'permission' ? '等待你审批工具权限' : '模型在等你回答';
      const type = waiting.structured && !waiting.submitted ? ' · ' +
        (waiting.options.length ? (waiting.multi ? '多选' : '单选') : '自由输入') + (waiting.optional ? '（可跳过）' : '（必答）') : '';
      $('runStatus').textContent = (waiting.agent ? label + ' · ' + waiting.agent : label) + type;
    }
    if (run?.replaying) $('runStatus').textContent = '正在恢复任务进度…';
    $('runPanel').classList.toggle('waiting', !!waiting); $('runPanel').classList.toggle('done', !!state.run && state.run.status !== 'running');
    const choices = $('choices');
    if (choices._waiting !== waiting || choices._run !== run) {
      choices.replaceChildren(); choices._waiting = waiting; choices._run = run;
      choices.classList.toggle('structured',!!waiting?.structured);
      choices.classList.toggle('multi',!!waiting?.multi);
      if (waiting) appendQuestionFiles(choices,waiting,run.id);
      for (const [index,text] of (waiting?.options || []).entries()) {
        const button = element('button','question-option',text); button.type = 'button'; button.dataset.index = index;
        button.onclick = () => {
          if (!isRunning() || state.run !== run || run.waiting !== waiting || waiting.submitted) return;
          if (!waiting.structured) {
            $('prompt').value = text; bindDraft(); saveDraft(); renderControls(); renderRun(); return;
          }
          if (!waiting.multi) { waiting.selected = [text]; waiting.custom = ''; $('questionCustom').value = ''; }
          else waiting.selected = waiting.options.filter(label=>label === text ? !waiting.selected.includes(label) : waiting.selected.includes(label));
          updateAnswer(waiting);
        };
        const detail = waiting.option_details?.[index];
        for (const value of [detail?.description,detail?.preview])
          if (typeof value === 'string' && value) button.append(element('small','',value));
        choices.append(button);
        appendQuestionFiles(choices,waiting,run.id,index);
      }
      if (waiting?.optional) {
        const skip = element('button','question-skip','跳过此题');
        skip.type = 'button'; skip.onclick = event => { if (waiting === structuredQuestion()) send(event,false,true); };
        choices.append(skip);
      }
      $('questionCustom').value = waiting?.custom || '';
      $('questionCustom').placeholder = waiting?.options?.length ? (waiting.multi ? '也可补充其他答案…' : '或输入其他答案…') : '输入你的回答…';
    }
    for (const button of choices.querySelectorAll('.question-option,.question-skip')) {
      button.disabled = state.busy || !state.connected || !supportsInput() || !!waiting?.submitted || !!pendingRequest();
      if (!button.hasAttribute('data-index')) continue;
      const label = waiting.options[button.dataset.index];
      button.setAttribute('aria-pressed',String(waiting.structured ? waiting.selected.includes(label) : draftMatchesTarget() && $('prompt').value.trim() === label));
    }
  }
  function updateReceipt(run,event) {
    const existing = event.call_id && run.byCall.get(event.call_id);
    if (existing) window.MWReceipts.mergeToolUpdate(existing,{...event});
    else { const tool = {...event}; run.tools.push(tool); if (event.call_id) run.byCall.set(event.call_id,tool); }
    run.toolRevision++;
  }
  function applyInput(run,event) {
    if (!event.id) return;
    const note = {...run.inputs.get(event.id),...event}; run.inputs.set(note.id,note);
    if (note.kind === 'answer') {
      if (note.question_id && run.waiting?.call_id === note.question_id) {
        run.waiting.submitted = true; forgetAnswer(run.waiting.key);
        if (run.waiting.structured && Array.isArray(note.selections)) {
          run.waiting.selected = note.selections; run.waiting.custom = note.custom || '';
        }
      }
      run.statusText = '回答已提交，等待 CLI 接收'; return;
    }
    if (note.kind !== 'note') return;
    updateReceipt(run,{call_id:'note-' + note.id,name:'user_followup',arguments:{text:note.text || '',attachments:note.attachments || []},
      send_now:note.send_now,status:note.consumed ? 'complete' : 'queued'});
    run.statusText = note.consumed ? 'CLI 已接收补充' : note.send_now ? '补充已提交，等待 CLI 接收' : '补充已排队，等待 CLI 接收';
  }
  function processEvents(run, events) {
    for (const event of events || []) {
      const child = event.agent_id || event.agent_label || event.parent_call_id ||
        event.segment?.agent_id || event.segment?.agent_label || event.segment?.parent_call_id;
      if (child && (event.type === 'delta' || event.type === 'result')) continue;
      if (event.type === 'delta') { run.draft = event.reset ? '' : run.draft + (event.text || ''); run.statusText = '正在生成…'; }
      else if (event.type === 'text') {
        const s = event.segment, text = typeof event.text === 'string' ? event.text : '', thought = s?.kind === 'thought';
        if (!child && !thought && !(s?.final === false && agentPrefix.test(text))) run.draft = '';
        if (s?.final !== false) { if (!child) run.output += text; }
        else if ((!s.kind || s.kind === 'text' || thought) && Number.isInteger(s.seq) && s.seq > 0 && (text.trim() || thought && Number.isInteger(s.elapsed_ms))) {
          const previous = run.process.get(s.seq), item = previous ? {...previous} :
            {text:text.replace(/^\n+/,''),saved:true,...(thought ? {kind:'thought',elapsed_ms:s.elapsed_ms} : {})};
          for (const key of ['agent_id','agent_label','parent_call_id']) if (s[key] || event[key]) item[key] = s[key] || event[key];
          if (s.saved === false) item.saved = false;
          if (!sameData(previous,item)) { run.process.set(s.seq,item); run.processRevision++; }
        }
      }
      else if (event.type === 'result') { run.output = event.text || ''; run.draft = ''; run.statusText = '正在保存回复…'; }
      else if (event.type === 'status' || event.type === 'error') {
        if (!child) run.statusText = event.text || '';
        if (event.returned_inputs?.length || event.returned_attachments?.length) {
          const returned = JSON.stringify([event.returned_inputs,event.returned_attachments?.map(file=>file.id)]);
          if (run.returned === returned) continue;
          run.returned = returned;
          const id = state.selected, texts = event.returned_inputs || [];
          if (texts.length) { $('prompt').value = [state.drafts[id],...texts].filter(Boolean).join('\n\n'); delete state.answerDrafts[id]; storage.write('answerDrafts',state.answerDrafts); saveDraft(); }
          for (const file of event.returned_attachments || []) {
            const files = state.attachments[id] ||= [];
            if (!files.some(f => f.id === file.id)) files.push({...file,localId:uuid(),status:'ready'});
          }
          saveAttachments(); renderDraftFiles();
        }
      }
      else if (event.type === 'tool') {
        updateReceipt(run,event);
        const tool = run.byCall.get(event.call_id) || event;
        if (event.status === 'waiting' && event.call_id) {
          if (run.waiting?.call_id !== event.call_id) run.waiting = makeWaiting(run,tool);
        }
        else if (run.waiting?.call_id === event.call_id) { forgetAnswer(run.waiting.key); run.waiting = null; run.statusText = '正在执行…'; }
        if (!tool.agent_id && !tool.agent_label && !tool.parent_call_id && !agentLaunch(tool) && tool.name !== 'codex_subAgentActivity')
          run.statusText = window.MWReceipts.toolStatusText(tool,run);
      } else if (event.type === 'input') applyInput(run,event);
      else if (event.type === 'input_ack') {
        for (const id of event.ids || []) {
          const note = run.inputs.get(id); if (!note) continue;
          note.consumed = true;
          if (note.kind === 'note') updateReceipt(run,{call_id:'note-' + id,status:'complete'});
          run.statusText = note.kind === 'answer' ? 'CLI 已接收回答' : 'CLI 已接收补充';
        }
      }
    }
  }
  function persistCache() {
    const previous = state.cached || {}, chats = { ...(previous.chatData || {}) };
    if (state.chat && !isCodex()) { delete chats[state.chat.id]; chats[state.chat.id] = { ...state.chat, messages: (state.chat.messages || []).slice(-100) }; }
    const keys = Object.keys(chats); for (const key of keys.slice(0, -8)) delete chats[key];
    state.cached = { bootstrap: state.bootstrap, chats: state.chats, project: state.project, query: state.query, archived: state.archived, chatData: chats, time: state.lastSync };
    if (previous.bootstrap !== state.bootstrap || previous.chats !== state.chats || previous.project !== state.project || previous.query !== state.query ||
        previous.archived !== state.archived || cacheChat !== state.chat && !isCodex()) storage.write('cache', state.cached);
    cacheChat = isCodex() ? null : state.chat;
  }
  let cacheChat = null;
  // The desktop can start new work independently. Keep its foreground view
  // fresh, but reserve short polling for work that is actually in progress.
  let retryDelay = 0, offline = false, suspended = false;
  function schedule() {
    clearTimeout(state.timer);
    if (!visible() || suspended || offline || !state.token || state.linkIssue?.auth) return;
    const interval = isRunning() ? 1500 : state.active.length || isCodex() ? 5000 : 30000;
    state.timer = setTimeout(() => sync(), retryDelay || interval);
  }
  function usesRecentListing() { return !state.project || Boolean(state.query && !isAuxiliary(state.project)); }
  async function loadListing() {
    if (!usesRecentListing()) return api('api/chats?' + new URLSearchParams({ project_id: state.project, archived: String(state.archived) }));
    // 搜索同时查标题和会话内容；由后台先筛选项目再分页，其他项目不会挤掉本项目的较早命中。
    const pages = [];
    for (let offset = 0; offset < state.limit; offset += 100) pages.push(api('api/chats/recent?' + new URLSearchParams({ limit: String(Math.min(100, state.limit - offset)), offset: String(offset), q: state.query, archived: String(state.archived), ...(state.project ? { project_id: state.project } : {}) })));
    const results = await Promise.all(pages), chats = results.flatMap(page => page.chats || []);
    return { chats, next_offset: results.at(-1)?.next_offset };
  }
  function listCodex() {
    return hasCodex() && !state.archived && $('archiveFilter').value !== 'mw' && !isAuxiliary(state.project);
  }
  function codexFilter() { return JSON.stringify([state.project, state.query]); }
  // Codex 按需刷新。桌面响应慢或不可用时，MW 的列表、发送和活动任务照常工作。
  async function loadCodexRows() {
    const generation = state.generation, filter = codexFilter();
    if (codex.loading?.generation === generation) return;
    if (codex.filter !== filter) Object.assign(codex, { rows: [], more: false, listError: '', filter });
    const job = codex.loading = { generation };
    const current = () => codex.loading === job && generation === state.generation && visible() && listCodex();
    const rows = new Map(), limit = state.limit;
    try {
      let offset = 0;
      do {
        const query = new URLSearchParams({limit: String(Math.min(100, limit - offset)), offset: String(offset)});
        if (state.project) query.set('project_id', state.project);
        if (state.query) query.set('q', state.query);
        const page = await api('api/codex/threads?' + query);
        if (!current()) return;
        for (const row of page.chats) if (row.native_codex === true && isCodex(row.id)) rows.set(row.id, row);
        offset = Number.isInteger(page.next_offset) && page.next_offset > offset ? page.next_offset : null;
      } while (offset !== null && offset < limit);
      codex.more = offset !== null;
      codex.listError = '';
      codex.rows = [...rows.values()];
    } catch (error) {
      if (!current()) return;
      codex.listError = '桌面 Codex 列表暂时不可用。';
      codex.rows = []; codex.more = false;
    } finally {
      if (codex.loading === job) { codex.loading = null; if (generation === state.generation && visible()) renderList(); }
    }
  }
  async function loadCodexChat(earlier = false) {
    const id = state.selected, generation = state.generation;
    if (!isCodex(id) || !hasCodex() || codex.detail?.generation === generation) return;
    const job = codex.detail = { generation };
    const current = () => codex.detail === job && generation === state.generation && visible() && hasCodex();
    const limit = earlier ? Math.min(codex.limit + 20, 100) : codex.limit;
    renderControls();
    try {
      const {chat} = await api('api/codex/thread?' + new URLSearchParams({id, limit: String(limit)}));
      if (!current()) return;
      if (chat?.id !== id || chat.native_codex !== true || !Array.isArray(chat.messages)) throw new Error('Codex 会话核对失败。');
      const area = $('messages'), anchor = earlier && area.querySelector('.message');
      const prev = state.chat, final = chat.messages.findLast(m => m.role === 'assistant' && m.phase === 'final_answer');
      if (!earlier && state.chatReady && final && !prev.messages.some(m => m.id === final.id) &&
          (state.view !== 'chat' || (narrow() && !$('workspace').classList.contains('show-chat')))) {
        toast('Codex 有新回复 · 点此查看', () => openFromToast(id)); buzz(25);
      }
      codex.detailError = ''; codex.limit = limit;
      state.chat = reuseChat(chat); state.chatReady = true;
      renderChat();
      if (anchor?.isConnected && state.view === 'chat') {
        // 将原来第一条消息留在屏幕下方，直接显示新加载的前文。
        area.scrollTop = Math.max(0, anchor.offsetTop - area.clientHeight * 0.75);
        state.newContent = false; updateJump();
      }
      if (earlier && limit === 100 && chat.has_more) toast('已显示最近 100 轮，更早记录可在电脑查看');
    } catch (error) {
      if (!current()) return;
      const unavailable = [401,403,404,410].includes(error.status);
      if (unavailable) state.chat = {id, title:'桌面 Codex', messages:[]};
      state.chatReady = false;
      codex.detailError = unavailable ? '会话不可用，请重新选择。' : 'Codex 未同步，已暂停发送。';
      renderChat();
    } finally {
      if (codex.detail === job) { codex.detail = null; renderControls(); }
    }
  }
  function syncCodex() {
    if (!hasCodex()) {
      codex.rows = []; codex.more = false; codex.loading = codex.detail = null;
      if (isCodex()) {
        state.chat = { id:state.selected, title:'桌面 Codex', messages:[] };
        state.chatReady = false; codex.detailError = '当前电脑未提供桌面 Codex 会话。';
      }
      return;
    }
    if (listCodex()) loadCodexRows();
    if (isCodex()) loadCodexChat();
  }
  // 前台同步时比较活动任务：别的会话完成或开始等你回答时给轻提示，点一下直接打开。
  function announceRuns() {
    const now = new Map(state.active.map(r => [r.id || r.chat_id, r])), before = state.knownActive;
    state.knownActive = new Map([...now].map(([id, r]) => [id, { waiting: !!r.waiting, title: r.title }]));
    // 交给 APP：退到后台后由原生服务接着检查这些任务。
    try { native?.setActive?.(JSON.stringify([...now].map(([id, r]) => ({ id, waiting: !!r.waiting, title: r.title || state.chats.find(c => c.id === id)?.title || '' })))); } catch {}
    if (!before) return;
    const viewing = id => id === state.selected && state.view === 'chat' && $('workspace').classList.contains('show-chat');
    const title = (id, fallback) => '「' + ((state.chats.find(c => c.id === id)?.title || fallback || '会话').slice(0, 24)) + '」';
    for (const [id, old] of before) if (!now.has(id) && !viewing(id)) { toast(title(id, old.title) + ' 已完成 · 点此查看', () => openFromToast(id)); buzz(25); return; }
    for (const [id, run] of now) if (run.waiting && !before.get(id)?.waiting && !viewing(id)) { toast(title(id, run.title) + ' 在等你回答 · 点此查看', () => openFromToast(id)); buzz([20, 60, 20]); return; }
  }

  // 系统通知由 APP 1.2.0 原生实现：退到后台后由前台服务检查活动任务，结束或提问时推送；点通知直接打开会话。
  function nativeStatus() { try { return JSON.parse(native?.notificationStatus?.() || 'null'); } catch { return null; } }
  function renderNotify() {
    const status = nativeStatus(), supported = !!native?.notificationStatus;
    $('notifyAlways').disabled = $('notifyTest').disabled = !supported; $('notifyAllow').hidden = !supported || !!status?.granted;
    $('notifyAlways').checked = status?.mode === 'always';
    $('notifyStatus').textContent = !supported ? (APP_VERSION ? '当前 APP ' + APP_VERSION + ' 不支持系统通知，请在「更新」里安装 APP 1.2.0 或更高版本。' : '浏览器中不提供系统通知；请使用 MW 遥控 APP 1.2.0 或更高版本。')
      : !status?.granted ? '尚未允许通知。点「允许通知」后，会话结束或模型提问时会提醒你。'
      : status.mode === 'always' ? '已开启：APP 在后台时持续关注电脑任务（约每分钟检查，有任务时每 15 秒）。' : '已开启：APP 退到后台且有任务进行时检查，任务都结束后自动停止。';
  }
  function openFromToast(id) { closeViewer(); if (state.view === 'settings') closeSettings(); chooseChat(id); }
  // Event offsets belong to one backend instance. A replacement can replay the same
  // worker journal into a shorter list. Preserve local drafts and accepted inputs.
  async function syncRun(run,generation) {
    const read = after => api('api/run?' + new URLSearchParams({id:run.id,after:String(after)}));
    const current = () => generation === state.generation && visible() && state.run === run;
    const rebuilding = () => { run.replaying = true; state.chatReady = false; renderControls(); renderRun(); };
    let data = await read(run.after);
    if (!current()) return;
    if (data.replaying) { rebuilding(); return; }
    if (run.after > 0 && (run.replaying || (data.instance_id && data.instance_id !== run.instanceId) || data.next < run.after)) {
      rebuilding();
      data = await read(0);
      if (!current() || data.replaying) return;
      Object.assign(run,{after:0,output:'',draft:'',waiting:null,tools:[],byCall:new Map(),process:new Map(),
        toolRevision:run.toolRevision+1,processRevision:run.processRevision+1,statusText:'正在执行…'});
      for (const note of run.inputs.values()) if (note.kind === 'note') applyInput(run,note);
    }
    run.replaying = false; run.instanceId = data.instance_id;
    if (!run.after) run.initialDraft = data.question_draft;
    processEvents(run,data.events); run.after = data.next; run.status = data.status;
    run.initialDraft = null;
    if (run.waiting?.dirty && run.waiting.retryOnSync) {
      run.waiting.retryOnSync = false; scheduleAnswerSave(run.waiting);
    }
  }
  async function sync(force = false, options = {}) {
    const visual = !!options.visual || !state.lastSync;
    if (!state.token || !visible() || suspended) return;
    if (state.syncing) {
      state.again = true;
      if (force) state.bootstrapAt = 0;
      if (visual) { state.syncVisual = true; state.againVisual = true; renderControls(); }
      return;
    }
    clearTimeout(state.timer); state.syncing = true; state.syncVisual = visual; state.again = false; state.againVisual = false;
    const generation = state.generation, selected = state.selected;
    renderControls();
    if (!state.chats.length && !state.lastSync) renderList();
    if (selected && !state.chatReady) renderChat();
    try {
      const needBootstrap = force || !state.bootstrap || Date.now() - state.bootstrapAt > 60000;
      const [bootstrap, listing, active, detail] = await Promise.all([
        needBootstrap ? api('api/bootstrap') : Promise.resolve(state.bootstrap), loadListing(), api('api/runs/active'), selected && !isCodex(selected) ? api('api/chat?' + new URLSearchParams({ id: selected })) : Promise.resolve(null)
      ]);
      if (generation !== state.generation || !visible()) return;
      if (!sameData(state.bootstrap,bootstrap)) state.bootstrap = bootstrap; if (needBootstrap) state.bootstrapAt = Date.now();
      if (!sameData(state.chats,listing.chats || [])) state.chats = listing.chats || []; state.next = listing.next_offset; state.active = active.runs || [];
      announceRuns();
      state.connected = true; state.lastSync = Date.now();
      if (detail) {
        syncedChat = state.chat = reuseChat(detail.chat);
        if (detail.active_run_id) {
          if (state.run?.id !== detail.active_run_id) state.run = { id: detail.active_run_id, status: 'running', after: 0, output: '', draft: '', waiting: null, inputs:new Map(), tools:[], byCall:new Map(), toolRevision:0, process:new Map(), processRevision:0, statusText: '正在执行…' };
          const run = state.run;
          await syncRun(run,generation);
          if (generation !== state.generation || !visible()) return;
          if (run.status !== 'running') {
            effortCache.delete(chatEffortKey(state.chat)); effortKey = ''; effortCap = null;
            const saved = await api('api/chat?' + new URLSearchParams({ id: selected }));
            if (generation !== state.generation || !visible()) return;
            syncedChat = state.chat = reuseChat(saved.chat); run.waiting = null; run.statusText = labels[run.status] || run.status;
          }
        } else {
          // A run can finish between foreground polls. Read its final events once so
          // any newly returned draft and attachments arrive along with the saved reply.
          const old = state.run;
          if (old?.status === 'running') {
            try {
              await syncRun(old,generation);
              if (generation !== state.generation || !visible() || old.replaying) return;
            } catch (error) {
              if (generation !== state.generation || !visible()) return;
              if (![400,404,410].includes(error.status)) throw error;
            }
          }
          state.run = null;
        }
        if (!isRunning()) state.chat = withDraftModel(state.chat);
        state.chatReady = !state.run?.replaying;
      }
      retryDelay = 0; offline = false; state.linkIssue = null;
      notice(); renderProjects(); syncCodex(); renderList(); renderChat(); persistCache();
    } catch (error) {
      if (generation === state.generation && visible() && !suspended) {
        retryDelay = Math.min(120000, retryDelay ? retryDelay * 2 : 15000);
        markDisconnected(error);
      }
    } finally {
      const nextVisual = state.againVisual;
      state.syncing = false; state.syncVisual = false; renderControls();
      if (!state.chats.length) renderList();
      if (state.selected && !state.chatReady) renderChat();
      if (state.again && visible() && state.token) { state.again = false; state.againVisual = false; queueMicrotask(() => sync(false, { visual: nextVisual })); } else schedule();
    }
  }
  // 返回手势逐层关闭（对话框、文件预览、设置、会话 → 列表），到列表才退出：
  // APP 1.3.4 起由原生返回键调用 window.mwBack()；浏览器和旧版 APP 走网页历史，每打开一层压一条记录。
  // Chromium 后退时会跳过没有用户手势时压入的记录（启动时恢复的会话、通知打开的会话），所以这类记录等下一次点按再压。
  let skipPop = 0, deferredLayer = ''; const afterPop = [];
  const narrow = () => matchMedia('(max-width: 760px)').matches;
  const layer = () => history.state?.mwLayer || '';
  function pushLayer(name) {
    if (skipPop) { afterPop.push(() => pushLayer(name)); return; }
    if (navigator.userActivation && !navigator.userActivation.isActive) { deferredLayer = name; return; }
    deferredLayer = '';
    try { history.pushState({ mwLayer: name }, ''); } catch {}
  }
  function popLayer(name) { if (deferredLayer === name) deferredLayer = ''; if (layer() === name) { skipPop++; history.back(); } }
  function layerOpen(name) {
    if (name === 'chat') return $('workspace').classList.contains('show-chat') && narrow() && state.view !== 'settings';
    if (name === 'settings') return state.view === 'settings';
    if (name === 'viewer') return !$('fileViewer').hidden;
    return !!document.querySelector('dialog[open]');
  }
  for (const type of ['pointerup', 'keydown']) window.addEventListener(type, () => {
    const name = deferredLayer; if (!name) return;
    deferredLayer = ''; if (layerOpen(name) && layer() !== name) try { history.pushState({ mwLayer: name }, ''); } catch {}
  }, true);
  window.mwBack = () => {
    const dialog = [...document.querySelectorAll('dialog[open]')].pop();
    if (!$('fileViewer').hidden) { closeViewer(); return true; }
    if (dialog) { if (dialog !== $('directorDialog') || allowDirectorClose()) dialog.close(); return true; }
    if (state.view === 'settings') { closeSettings(); return true; }
    if ($('workspace').classList.contains('show-chat') && narrow()) { showList(); return true; }
    return false;
  };

  // 临时查看电脑上的文件：只读，内容只在本页面，关闭即清空，不写入手机存储。
  let viewerText = '', viewerGeneration = 0;
  function mentionedFiles() {
    const seen = new Set(), list = [];
    for (const node of [...$('messages').querySelectorAll('.file-reference')].reverse()) {
      const path = node.title || node.textContent; const key = path.toLocaleLowerCase();
      if (path && !seen.has(key)) { seen.add(key); list.push(path); }
    }
    return list.slice(0, 30);
  }
  function openFilesDialog() {
    if (!state.chat || isCodex()) return;
    const list = $('mentionedFiles'), files = mentionedFiles(); list.replaceChildren();
    $('mentionedTitle').hidden = !files.length;
    for (const path of files) {
      const button = element('button'), name = path.split(/[\\/]/).pop(); button.type = 'button';
      button.append(document.createTextNode(name), element('span', '', path));
      button.addEventListener('click', () => { $('filesDialog').close(); openFile(path); }); list.append(button);
    }
    $('filePath').value = ''; $('filesDialog').showModal(); pushLayer('dialog');
  }
  function fileSize(bytes) { return bytes < 1024 ? bytes + ' B' : bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KB' : (bytes / 1048576).toFixed(2) + ' MB'; }
  // 查看器：预览（Markdown/HTML 渲染、图片、音视频、PDF 交给 APP 阅读器）/ 文字 / 源码，另可交给其他应用。
  let viewerData = null, viewerTicket = null, viewerQuery = null;
  const canNative = name => typeof native?.[name] === 'function';
  const restrictedHtml = () => (!!APP_VERSION || !!native) && nativeStatus()?.bridge_guarded !== true;
  const restrictedFile = () => restrictedHtml() && (viewerData?.kind === 'html' || /^(text\/html|application\/xhtml\+xml|image\/svg\+xml)(?:;|$)/i.test(viewerData?.mime || ''));
  function viewerAccess() {
    if (!viewerData) return;
    const restricted = restrictedFile();
    const notes = [viewerData.warning, viewerData.truncated ? '文件较长，只显示前 200000 字。' : '',
      restricted ? '当前 APP 仅显示静态网页。请在「设置 → 更新」安装新版，再使用网页交互或其他应用打开。' : ''].filter(Boolean);
    $('viewerNote').textContent = notes.join(' '); $('viewerNote').hidden = !notes.length;
    $('viewerExternal').disabled = restricted;
  }
  async function fileTicket() {
    if (viewerTicket && viewerTicket.at > Date.now() - 10 * 60 * 1000) return viewerTicket;
    const generation = viewerGeneration;
    const data = await api('api/file/ticket?' + viewerQuery);
    if (generation !== viewerGeneration) throw new Error('预览已切换。');
    viewerTicket = { ...data, href: new URL(data.url, BASE).href, at: Date.now() };
    return viewerTicket;
  }
  async function openExternal() {
    if (restrictedFile()) { toast('请先在「设置 → 更新」安装新版 APP。'); return; }
    try {
      const ticket = await fileTicket();
      if (canNative('openFile')) { native.openFile(ticket.href, ticket.name, ticket.mime || '', 'external'); toast('正在下载，完成后选择应用…'); }
      else window.open(ticket.href, '_blank', 'noopener');
    } catch (error) { notice(errorText(error)); }
  }
  async function openPdfReader() {
    try { const ticket = await fileTicket(); native.openFile(ticket.href, ticket.name, 'application/pdf', 'pdf'); toast('正在打开 PDF 阅读器…'); }
    catch (error) { notice(errorText(error)); }
  }
  function viewerTabs(data) {
    const tabs = [];
    if (data.kind === 'markdown') tabs.push(['preview', '预览'], ['source', '源码']);
    else if (data.kind === 'html') tabs.push(['preview', '网页'], ['source', '源码']);
    else if (data.kind === 'pdf') tabs.push(['preview', '页面'], ['text', '文字']);
    else if (data.kind === 'document') tabs.push(['text', '文字']);
    return tabs;
  }
  function badge(data) { const box = element('div', 'viewer-card'); box.append(element('span', 'file-badge', (data.name.split('.').pop() || 'file').slice(0, 4))); return box; }
  async function showView(view) {
    const data = viewerData, body = $('viewerBody'); if (!data) return;
    viewerAccess();
    const generation = viewerGeneration;
    for (const tab of $('viewerTabs').children) tab.setAttribute('aria-selected', String(tab.dataset.view === view));
    body.replaceChildren(); body.classList.remove('framed'); body.scrollTop = 0; viewerText = ''; $('viewerWrap').hidden = true;
    const textView = text => { body.append(element('pre', '', text || '（没有可显示的文字）')); viewerText = text || ''; $('viewerWrap').hidden = !text; };
    if (data.kind === 'image') {
      const img = element('img'); img.alt = data.name; img.src = data.data_url; img.addEventListener('click', () => img.classList.toggle('natural')); body.append(img);
    } else if (data.kind === 'markdown' && view === 'preview') {
      const content = element('div', 'message-content'); if (window.MWMarkdown?.render) window.MWMarkdown.render(content, data.text); else content.textContent = data.text; body.append(content); viewerText = data.text;
    } else if (data.kind === 'html' && view === 'preview') {
      body.append(element('p', 'viewer-loading', '正在加载网页…'));
      try {
        const ticket = await fileTicket(); if (generation !== viewerGeneration) return;
        // Old WebViews expose their unguarded native port to every frame. Fail closed
        // until the installed shell confirms capability checks, including late injection.
        const frame = element('iframe'); frame.title = data.name; frame.setAttribute('sandbox', restrictedHtml() ? '' : 'allow-scripts allow-popups allow-popups-to-escape-sandbox allow-forms allow-modals'); frame.setAttribute('referrerpolicy', 'no-referrer'); frame.src = ticket.href;
        body.classList.add('framed'); body.replaceChildren(frame); viewerText = data.text || '';
      } catch (error) { body.replaceChildren(element('p', 'viewer-loading', errorText(error))); }
    } else if (data.kind === 'pdf' && view === 'preview') {
      const card = badge(data);
      if (canNative('openFile')) {
        const open = element('button', 'primary', '用 APP 内阅读器查看'); open.type = 'button'; open.addEventListener('click', openPdfReader);
        card.append(element('p', '', '按页渲染，可双指缩放；返回即回到这里。'), open);
      } else if (APP_VERSION) card.append(element('p', '', 'APP ' + APP_VERSION + ' 没有内置 PDF 阅读器，请到「设置 → 更新」安装新版，或点右上角交给其他应用。'));
      else {
        try { const ticket = await fileTicket(); if (generation !== viewerGeneration) return; const frame = element('iframe'); frame.title = data.name; frame.src = ticket.href; body.classList.add('framed'); body.append(frame); return; }
        catch (error) { card.append(element('p', '', errorText(error))); }
      }
      body.append(card);
    } else if (data.kind === 'audio' || data.kind === 'video') {
      body.append(element('p', 'viewer-loading', '正在准备播放…'));
      try {
        const ticket = await fileTicket(); if (generation !== viewerGeneration) return;
        const media = element(data.kind); media.controls = true; media.preload = 'metadata'; media.src = ticket.href; if (data.kind === 'video') media.setAttribute('playsinline', '');
        body.replaceChildren(badge(data), media);
      } catch (error) { body.replaceChildren(element('p', 'viewer-loading', errorText(error))); }
    } else if (data.kind === 'binary') {
      const card = badge(data); card.append(element('p', '', data.warning || '这个文件不能在手机上直接预览。'));
      if (data.raw) { const open = element('button', 'primary', canNative('openFile') ? '用其他应用打开' : '下载 / 新窗口打开'); open.type = 'button'; open.disabled = restrictedFile(); open.addEventListener('click', openExternal); card.append(open); }
      body.append(card);
    } else textView(data.text);
    $('viewerCopy').disabled = !viewerText;
  }
  async function openFile(path,question = {}) {
    path = String(path || '').trim(); if (!path || !state.selected || isCodex()) return;
    if (!state.connected) { notice('电脑未连接，暂时不能打开文件。'); return; }
    const generation = ++viewerGeneration, body = $('viewerBody');
    if ($('fileViewer').hidden) { $('fileViewer').hidden = false; pushLayer('viewer'); }
    viewerData = null; viewerTicket = null; viewerQuery = new URLSearchParams({chat_id:state.selected,path,...question});
    $('viewerName').textContent = path.split(/[\\/]/).pop() || path; $('viewerMeta').textContent = '正在从电脑读取…';
    $('viewerNote').hidden = true; $('viewerCopy').disabled = true; $('viewerWrap').hidden = true; $('viewerTools').hidden = true; viewerText = '';
    body.classList.remove('framed'); body.replaceChildren(skeletonViewer());
    try {
      const data = await api('api/file?' + viewerQuery);
      if (generation !== viewerGeneration || $('fileViewer').hidden) return;
      viewerData = data;
      $('viewerName').textContent = data.name; $('viewerMeta').textContent = [fileSize(data.size), date(data.modified) + ' 修改', data.path].join(' · ');
      viewerAccess();
      const tabs = viewerTabs(data), tabBox = $('viewerTabs'); tabBox.replaceChildren();
      for (const [view, label] of tabs) { const tab = element('button', '', label); tab.type = 'button'; tab.dataset.view = view; tab.setAttribute('role', 'tab'); tab.addEventListener('click', () => showView(view)); tabBox.append(tab); }
      $('viewerExternal').hidden = !data.raw || data.kind === 'binary'; $('viewerExternal').textContent = canNative('openFile') ? '其他应用打开' : '下载';
      $('viewerTools').hidden = tabs.length < 2 && $('viewerExternal').hidden;
      await showView(tabs[0]?.[0] || 'text');
      if (data.kind === 'pdf' && canNative('openFile') && generation === viewerGeneration) openPdfReader();
    } catch (error) {
      if (generation !== viewerGeneration) return;
      $('viewerMeta').textContent = '没有打开'; body.replaceChildren(errorBlock(errorText(error)));
    }
  }
  function closeViewer(fromHistory = false) {
    if ($('fileViewer').hidden) return;
    viewerGeneration++; $('fileViewer').hidden = true; $('viewerBody').replaceChildren(); $('viewerBody').classList.remove('framed'); viewerText = ''; viewerData = null; viewerTicket = null;
    if (!fromHistory) popLayer('viewer');
  }
  function closeTop() {
    const dialog = [...document.querySelectorAll('dialog[open]')].pop();
    if (!$('fileViewer').hidden) closeViewer(true);
    else if (dialog === $('directorDialog') && dialog) {
      if (allowDirectorClose()) { dialog._popped = true; dialog.close(); }
      else pushLayer('dialog');
    }
    else if (dialog) dialog.close();
    else if (state.view === 'settings') closeSettings(true);
    else if ($('workspace').classList.contains('show-chat')) showList(true);
  }
  function showList(fromHistory = false) {
    closeViewer(); saveDraft(); $('workspace').classList.remove('show-chat'); renderList();
    if (!fromHistory) popLayer('chat');
  }
  function chooseChat(id) {
    syncedChat = null;
    if (!$('workspace').classList.contains('show-chat') && narrow()) pushLayer('chat');
    saveDraft(); state.generation++; state.selected = id; storage.write('selected', id);
    codex.limit = 12; codex.detailError = ''; codex.detail = null;
    state.chat = isCodex(id) ? codex.rows.find(c => c.id === id) || {id, title:'桌面 Codex', messages:[]}
      : state.cached?.chatData?.[id] || state.chats.find(c => c.id === id) || { id, messages: [] };
    state.chat = withDraftModel(state.chat);
    state.run = null; state.chatReady = false; state.rendered = ''; $('prompt').value = state.drafts[id] || ''; renderDraftFiles();
    $('workspace').classList.add('show-chat'); renderList(); renderChat(true); sync();
  }
  function resetConnection(token) {
    syncedChat = null;
    retryDelay = 0; state.linkIssue = null;
    clearTimeout(state.timer); for (const controller of state.controllers) controller.abort();
    picker = null;
    state.generation++; state.token = token; state.bootstrap = null; state.bootstrapAt = 0; state.chats = []; state.active = [];
    state.chat = null; state.run = null; state.selected = ''; state.project = ''; state.query = ''; state.archived = false; state.next = null;
    state.connected = false; state.syncVisual = false; state.againVisual = false; state.chatReady = false; state.lastSync = 0; state.drafts = {}; state.requests = {}; state.cached = null; state.rendered = ''; state.modes = {}; state.quotaData = null; clearInterval(state.quotaPoll); state.quotaPoll = null; state.quotaPending = new Set(); state.quotaCollapsed = new Set(); state.quotaAll = false; state.quotaLoading = false; state.quotaFolding = 0; state.quotaBusy = false; state.processData = null; state.knownActive = null; state.attachments = {}; previews.clear(); native?.setToken?.(token || '');
    state.answerDrafts = {}; state.questionAnswers = {}; state.draftModels = {}; guardEnabled = false; paintGuard(); cacheChat = null;
    Object.assign(codex, codexState());
    storage.clear(); if (token) storage.write('token', token);
    $('prompt').value = ''; $('search').value = ''; $('archiveFilter').value = 'false'; $('workspace').classList.remove('show-chat');
    renderProjects(); renderList(); renderChat(); renderControls();
  }

  // Save the selected files on the computer, then include their IDs when sending.
  const previews = new Map();
  function draftFiles(id = state.selected) { return state.attachments[id] || []; }
  function saveAttachments() { saveDraftModel(); storage.write('attachments', Object.fromEntries(Object.entries(state.attachments).filter(([, list]) => list.length).map(([key, list]) => [key, list.map(({ localId, name, size, kind, status, id, error, warning }) => ({ localId, name, size, kind, status: status === 'uploading' ? 'error' : status, id, warning, error: status === 'uploading' ? '上传被打断，请移除后重新添加。' : error }))]))); }
  function renderDraftFiles() {
    const box = $('draftFiles'), list = draftFiles(); box.replaceChildren(); box.hidden = !list.length;
    for (const item of list) {
      const chip = element('div', 'draft-file'); chip.dataset.status = item.status;
      const preview = previews.get(item.localId);
      if (preview) { const img = element('img'); img.src = preview; img.alt = ''; chip.append(img); }
      else chip.append(element('span', 'file-badge', (item.name.split('.').pop() || 'file').slice(0, 4)));
      const text = element('div'); text.append(element('b', '', item.name), element('small', '', item.status === 'error' ? item.error || '上传失败' : item.status === 'uploading' ? '上传中' : [fileSize(item.size), item.warning].filter(Boolean).join(' · ')));
      const remove = element('button', '', '×'); remove.type = 'button'; remove.setAttribute('aria-label', '移除 ' + item.name);
      remove.addEventListener('click', () => { state.attachments[state.selected] = draftFiles().filter(x => x !== item); previews.delete(item.localId); saveAttachments(); renderDraftFiles(); renderControls(); });
      chip.append(text, remove); box.append(chip);
    }
  }
  async function addFiles(fileList) {
    const chatId = state.selected; if (!chatId || !state.connected || isCodex(chatId)) return;
    const list = state.attachments[chatId] = draftFiles(chatId).slice();
    const queue = [];
    for (const file of fileList) {
      const item = { localId: uuid(), name: file.name || 'image.jpg', size: file.size, kind: /^image\//.test(file.type) ? 'image' : 'file', status: 'uploading' };
      list.push(item); queue.push([file, item]);
      if (item.kind === 'image') {
        const reader = new FileReader();
        reader.onload = () => {
          if (!draftFiles(chatId).includes(item)) return;
          previews.set(item.localId, String(reader.result));
          if (state.selected === chatId) renderDraftFiles();
        };
        reader.readAsDataURL(file);
      }
    }
    saveAttachments(); renderDraftFiles(); renderControls();
    for (const [file, item] of queue) {
      try {
        const response = await fetch(new URL('api/attachments?' + new URLSearchParams({ chat_id: chatId, name: item.name }), BASE), {
          method: 'POST', body: file, cache: 'no-store', credentials: 'omit', redirect: 'error',
          headers: { Authorization: 'Bearer ' + state.token, 'Content-Type': 'application/octet-stream', Accept: 'application/json' } });
        let data = {}; try { data = await response.json(); } catch {}
        if (!response.ok || !data.attachment?.id) throw Object.assign(new Error(data.error || (response.status === 413 ? '文件太大，服务器拒收。' : '附件未保存成功。')),{status:response.status});
        Object.assign(item, { id: data.attachment.id, status: 'ready', kind: data.attachment.kind || item.kind, warning: data.warning || data.attachment.warning || '', error: '' });
        if (data.warning) toast(item.name + '：' + data.warning);
      } catch (error) { item.status = 'error'; item.error = errorText(error); }
      saveAttachments(); if (state.selected === chatId) { renderDraftFiles(); renderControls(); }
    }
  }
  // 任务权限固定为完全访问；只能纯聊天（不支持工具）的模型自动按聊天发送。
  function sendMode(chat) {
    const source = state.bootstrap?.providers?.find(p => p.id === chat.provider);
    const meta = (source?.models || []).find(m => (typeof m === 'string' ? m : m?.id) === chat.model);
    const caps = meta && typeof meta === 'object' ? meta.capabilities : null;
    if (Array.isArray(caps)) return caps.length && !caps.some(c => ['tools','tool_use','function_calling'].includes(c)) ? 'chat' : 'full';
    return caps?.tools === false || caps?.tool_use === false ? 'chat' : 'full';
  }
  async function promoteNote(run, inputId) {
    const note = run.inputs.get(inputId);
    if (state.run !== run || !alternateDelivery() || !state.connected || !state.chatReady || state.busy || pendingRequest() || !note || note.kind !== 'note' || note.consumed || note.send_now) return;
    state.busy = true; renderControls();
    try {
      const result = await api('api/run/input',{run_id:run.id,input_id:inputId,send_now:true});
      if (state.run === run) { applyInput(run,{...note,...result}); renderChat(); toast('补充已提交，等待 CLI 接收'); }
      sync();
    } catch (error) { notice(errorText(error)); }
    finally { state.busy = false; renderControls(); }
  }
  async function send(event, alternate = false, skip = false) {
    event?.preventDefault(); if (state.busy || pendingRequest() || !state.connected || !state.chatReady || !state.chat || state.chat.origin === 'delegation') return;
    if (composing || event?.isComposing || event?.keyCode === 229 || draftModelIssue()) return;
    const q = structuredQuestion();
    if ((skip && !q?.optional) || (q && !skip && !q.selected.length && !q.custom.trim())) return;
    const answer = q ? {selections:skip ? [] : q.selected.slice(),custom:skip ? '' : q.custom.trim(),...(skip ? {skipped:true} : {})} : null;
    const text = q ? [...answer.selections,answer.custom].filter(Boolean).join(', ') : $('prompt').value.trim(), files = isRunning() && !followupFiles() ? [] : draftFiles(), ready = files.filter(a => a.status === 'ready');
    if (files.some(a => a.status === 'uploading')) { notice('附件还在上传，请稍候。'); return; }
    if (!skip && !text && !ready.length) return;
    if (q && text.length > 20000) { notice('回答请控制在 20000 字以内。'); return; }
    const id = state.selected, original = $('prompt').value, chat = state.chat, running = isRunning(), run = state.run;
    const desktop = isCodex(id);
    if (chat.id !== id || (desktop ? !codexReady() || !text || running || files.length : chat.native_codex)) return;
    if ((!q && text && !draftMatchesTarget()) || (running && (!supportsInput() || run.waiting?.submitted)) || (alternate && !alternateDelivery())) return;
    if (guardEnabled && event?.type !== 'keydown' && !confirm(skip ? '确定跳过这道题？' : '发送保护已开启，确认发送当前内容？')) return;
    if (!q) saveDraft();
    state.busy = true; renderControls(); renderRun(); notice();
    const team = teamSelection(chat);
    const snapshot = state.draftModels[id];
    const route = team ? { mode: 'team', team_config: teamConfig(team) } : { mode: sendMode(chat), ...effortField(chat),
      ...(snapshot?.effort || (snapshot && syncedChat?.effort && !chat.effort) ? {effort:chat.effort || ''} : {}),
      ...(supportsDirector() && typeof snapshot?.team_assist === 'boolean' && snapshot.team_assist !== syncedChat?.team_assist ?
        {team_assist:snapshot.team_assist} : {}) };
    const waiting = running && run.waiting, now = selectedProvider()?.default_send_now !== false;
    const body = desktop ? { chat_id: id, text } : running ? { run_id: run.id, text, ...(waiting ? {call_id:waiting.call_id,...answer} : {}),
      ...(alternateDelivery() ? {send_now:alternate ? !now : now} : {}), ...(ready.length ? { attachment_ids: ready.map(a => a.id) } : {}) } : { chat_id: id, provider: chat.provider, model: chat.model, text, ...route, ...(ready.length ? { attachment_ids: ready.map(a => a.id) } : {}) };
    try {
      const sent = await api(desktop ? 'api/codex/queue' : running ? 'api/run/input' : 'api/send', body);
      if (q) { q.submitted = true; forgetAnswer(q.key); }
      else clearSentDraft(id,original);
      if (ready.length) { state.attachments[id] = draftFiles(id).filter(a => !ready.includes(a)); for (const a of ready) previews.delete(a.localId); saveAttachments(); if (state.selected === id) renderDraftFiles(); }
      if (state.selected === id) {
        if (running && state.run === run) { applyInput(run,{text,attachments:ready,...sent}); renderChat(); }
        if (desktop) codex.detail = null;
        notice(); toast(desktop ? '已排队，等待电脑 Codex 接收' : running ? (waiting ? '回答已提交，等待 CLI 接收' : sent?.delivery === 'queued' && !sent.send_now ? '补充已排队，等待 CLI 接收' : '补充已提交，等待 CLI 接收') : '已发送，电脑继续执行'); buzz(15);
      }
      sync();
    } catch (error) {
      if (connectionIssue(error) && (pendingRequest() || error.status===401)) markDisconnected(error);
      else notice(errorText(error));
    } finally { state.busy = false; renderControls(); renderRun(); }
  }
  let picker = null;
  const providerName = source => source?.picker_label || source?.label || source?.name || source?.id || '';
  const catalogOwner = source => source.api_source_id || source.id;
  const modelId = value => typeof value === 'string' ? value : value?.id || '';
  const familyNames = ['Claude', 'GPT', 'Grok', 'Gemini', 'DeepSeek', 'Kimi', 'Qwen'];
  function modelFamily(model) {
    if (model.picker_brand) return model.picker_brand;
    const declared = familyNames.find(name => name.toLowerCase() === model.family?.toLowerCase());
    if (declared) return declared;
    const id = model.id.toLowerCase();
    if (/(^|[\/_-])(gpt|o[134])|^gpt/.test(id)) return 'GPT';
    if (/moonshot|^k[23](?:$|[-.])/.test(id)) return 'Kimi';
    if (/qwq/.test(id)) return 'Qwen';
    return familyNames.find(name => id.includes(name.toLowerCase())) || '其他';
  }
  function unavailableModel(model) {
    if (model.selectable === false || model.id.includes('*')) return '不可直接调用';
    const caps = model.capabilities || {};
    if (Array.isArray(caps)) {
      if (caps.includes('non_chat') || (caps.some(c => ['image_generation','audio_generation','embedding','video','rerank'].includes(c)) && !caps.some(c => ['text','chat'].includes(c)))) return '专用模型';
    } else {
      if (caps.text === false || caps.chat === false || ((caps.image_generation || caps.audio_generation || caps.embedding || caps.video) && caps.text !== true && caps.chat !== true)) return '专用模型';
      if (caps.tools === false || (caps.tools === undefined && caps.tool_use === false)) return '仅聊天';
    }
    return /embedding|rerank|whisper|(?:^|[-_/])tts(?:$|[-_/])|dall-e|imagen|flux|stable-diffusion|veo|text-to-(image|video|speech)/i.test(model.id) ? '专用模型' : '';
  }
  function teamSelection(chat) {
    if (!chat) return null;
    return Object.hasOwn(chat, 'team_selection') ? chat.team_selection : (chat.team || chat.team_id) ? { mode: 'auto' } : null;
  }
  const teamLabel = team => '托管项目组 · ' + (team.name || ({auto:'自动配置', preset:'命名预设', history:'历史配置'}[team.mode]));
  const teamConfig = team => team ? { mode: team.mode, ...(team.id ? { id: team.id } : {}) } : null;
  const sameTeam = (left, right) => left?.mode === right?.mode && left?.id === right?.id;
  function sourceModels(view, source) {
    if (source.picker_unavailable) return [];
    if (source.picker_filtered) return view.catalogs.get(source.id) ?? source.models ?? [];
    const owner = catalogOwner(source);
    if (view.catalogs.has(owner)) return view.catalogs.get(owner);
    const catalog = source.api_source_id && state.bootstrap.providers.find(p => p.id === owner) || source;
    if (catalog.models?.length || catalog.models_loaded) return catalog.models || [];
    return source.models?.length ? source.models : source.model ? [source.model] : [];
  }
  function displaysModel(row, id) {
    return modelId(row) === id || Object.values(row?.effort_variants || {}).includes(id);
  }
  function modelTitle(source, id) {
    const row = source?.models?.find(model => displaysModel(model, id));
    if (row) return row.label || modelId(row);
    return source?.id === 'agy_cli' ? String(id || '').replace(/^(gemini-.+|claude-.+)-(?:low|medium|high|xhigh|max)$/i,'$1') : id;
  }
  function defaultRoute(view) {
    const boot = state.bootstrap, preferred = boot.providers.find(p => p.id === boot.default_provider);
    for (const source of [preferred, ...boot.providers]) {
      if (!source || source.exclude_auto || source.configured === false || source.picker_unavailable) continue;
      const models = sourceModels(view, source);
      // A cold native CLI can advertise a preview before its full catalog is read.
      if (!source.picker_filtered && source === preferred && source.kind === 'cli' && source.models_loaded === false && boot.default_model) {
        const saved = models.find(m => modelId(m) === boot.default_model);
        if (!unavailableModel(typeof saved === 'object' ? saved : {id:boot.default_model})) return {provider:source.id,model:boot.default_model};
      }
      const choices = models.filter(m => modelId(m) && !unavailableModel(typeof m === 'string' ? {id:m} : m));
      const desired = [source === preferred ? boot.default_model : '', source.model, modelId(choices.find(m => m.default))];
      const id = desired.find(id => id && choices.some(m => displaysModel(m,id))) || modelId(choices[0]);
      if (id) return { provider: source.id, model: id };
    }
    return null;
  }
  function pickerSources() {
    const kind = $('pickerKind').value;
    return (state.bootstrap?.providers || []).filter(p => !p.picker_unavailable && (!p.picker_filtered || p.models?.length || p.models_loaded === false) && (!kind || (p.kind || 'api') === kind));
  }
  function filterSources() {
    const select = $('pickerSource'), kind = $('pickerKind').value;
    select.replaceChildren(new Option('所有来源', ''));
    for (const source of pickerSources()) select.add(new Option(providerName(source) + (source.configured === false ? ' · 未配置' : ''), source.id));
    select.hidden = $('pickerFamily').hidden = kind === 'team';
    const family = $('pickerFamily'), selected = family.value;
    const choices = new Set(pickerSources().flatMap(p => (p.models || []).map(m => modelFamily(typeof m === 'string' ? {id:m} : m))));
    family.replaceChildren(new Option('全部系列',''), ...[...choices].sort().map(name => new Option(name,name)));
    family.value = kind !== 'team' && choices.has(selected) ? selected : '';
  }
  function pickerStatus(message) {
    $('pickerStatus').textContent = message; $('pickerStatus').hidden = !message;
  }
  function renderPicker() {
    const view = picker;
    if (!view?.dialog.open) return;
    const sources = pickerSources(), chosen = view.route, team = view.team;
    if ($('pickerAssistRow')) {
      $('pickerAssistRow').hidden = !supportsDirector() || !!team || !chosen || sendMode(chosen) !== 'full'
        || (view.edit && state.chat?.origin === 'delegation');
    }
    const selectedSource = (state.bootstrap.providers || []).find(p => p.id === chosen?.provider);
    $('pickerToggle').textContent = team ? teamLabel(team) : chosen ? [modelTitle(selectedSource,chosen.model), providerName(selectedSource) || chosen.provider].join(' · ') : '选择模型';
    if ($('pickerPanel').hidden) return;
    const kind = $('pickerKind').value, sourceId = $('pickerSource').value, family = $('pickerFamily').value;
    const query = $('pickerSearch').value.trim(), needle = query.toLowerCase();
    const rows = [], list = $('pickerList');
    $('pickerSearch').placeholder = sourceId ? '搜索模型 ID 或名称' : '搜索模型、来源或项目组';
    const add = (name, detail, pick, active, disabled = '') => {
      const button = element('button'); button.type = 'button'; button.disabled = !!disabled;
      button.setAttribute('aria-pressed', String(!!active));
      button.append(element('strong', '', name), element('small', '', [detail, disabled].filter(Boolean).join(' · ')));
      button.addEventListener('click', () => { view.dirty = true; pick(); togglePicker(false); $('pickerToggle').focus(); });
      return button;
    };
    if ((!kind || kind === 'team') && !sourceId && !family && view.teams) {
      for (const item of view.teams) {
        const title = teamLabel(item), group = {auto:'按项目设置',preset:'命名预设',history:'历史配置'}[item.mode];
        if ([title,group].join(' ').toLowerCase().includes(needle)) {
          const row = add(title,group,() => { view.team = item; },sameTeam(team,item));
          row.dataset.teamMode = item.mode; if (item.id) row.dataset.teamId = item.id; rows.push(row);
        }
      }
    }
    const matches = [];
    let exactKnown = false;
    for (const source of sources.filter(p => !sourceId || p.id === sourceId)) {
      const seen = new Set();
      for (const raw of sourceModels(view, source)) {
        const model = typeof raw === 'string' ? {id: raw} : raw;
        if (!model?.id || seen.has(model.id) || (source.picker_filtered && unavailableModel(model))) continue;
        seen.add(model.id);
        if (source.id === sourceId && model.id === query) exactKnown = true;
        const f = modelFamily(model), label = model.label || model.name || model.id;
        if ((family && family !== f) || ![f,model.id,label,providerName(source)].join(' ').toLowerCase().includes(needle)) continue;
        const frequencyIds = new Set([model.id, ...Object.values(model.effort_variants || {})]);
        let frequency = 0;
        for (const id of frequencyIds) frequency += view.frequencies.get(JSON.stringify([source.id,id])) || 0;
        matches.push({source,model,label,frequency,family:f});
      }
    }
    matches.sort((a,b) => b.frequency-a.frequency || (a.model.picker_rank ?? Number.MAX_SAFE_INTEGER)-(b.model.picker_rank ?? Number.MAX_SAFE_INTEGER) || a.family.localeCompare(b.family) || a.label.localeCompare(b.label) || a.source.id.localeCompare(b.source.id) || a.model.id.localeCompare(b.model.id));
    const customSource = sources.find(p => p.id === sourceId);
    const custom = customSource && !customSource.picker_filtered && customSource.configured !== false && query && !exactKnown && !unavailableModel({id:query});
    const count = rows.length + matches.length + (custom ? 1 : 0);
    for (const {source,model,label,frequency} of matches.slice(0,view.limit)) {
      const detail = [providerName(source), label !== model.id ? model.id : '', frequency ? '提交 ' + frequency + ' 次' : ''].filter(Boolean).join(' · ');
      const row = add(label,detail,() => { view.route = {provider:source.id,model:model.id}; view.team = null; },!team && chosen?.provider === source.id && displaysModel(model, chosen?.model), source.configured === false ? '未配置' : unavailableModel(model));
      row.dataset.provider = source.id; row.dataset.model = model.id; rows.push(row);
    }
    if (matches.length > view.limit) {
      const more = element('button','','显示更多'); more.type = 'button';
      more.addEventListener('click', () => { view.limit += 80; renderPicker(); }); rows.push(more);
    }
    if (custom) rows.push(add('使用精确 ID · ' + query, providerName(customSource), () => { view.route = {provider:sourceId,model:query}; view.team = null; }, false));
    $('pickerCount').textContent = count ? count + ' 个选项' : !state.bootstrap.providers.some(p => p.picker_filtered) && !sourceId && query && kind !== 'team' ? '无匹配。选择来源可填写精确 ID。' : '没有匹配的选项';
    list.replaceChildren(...rows);
  }
  function loadPickerSource(view, source, refresh) {
    const owner = catalogOwner(source), previous = view.requests.get(owner);
    if (previous && (!refresh || previous.refresh)) return previous.promise;
    if (!refresh && view.catalogs.has(owner)) return Promise.resolve();
    const query = new URLSearchParams({provider:owner}); if (refresh) query.set('refresh','1');
    const request = { refresh }; view.requests.set(owner, request);
    request.promise = api('api/models?' + query).then(data => {
      if (!Array.isArray(data.models)) throw new Error('模型目录格式无效');
      if (view !== picker || view.requests.get(owner) !== request) return;
      view.catalogs.set(owner, data.models);
      for (const p of state.bootstrap.providers) {
        if (catalogOwner(p) !== owner) continue;
        const models = data.source_catalogs?.[p.id] ?? data.models;
        view.catalogs.set(p.id, models);
        p.models = models; p.models_loaded = true;
        if (p.picker_filtered && models.length) p.picker_unavailable = false;
        if (p.kind === 'cli') p.model = modelId(models.find(m => m.default) || models.find(m => displaysModel(m,p.model)) || models[0]);
      }
      if (!view.edit && !view.dirty) view.route = defaultRoute(view);
      const selectedSource = $('pickerSource').value;
      filterSources();
      if ([...$('pickerSource').options].some(o => o.value === selectedSource)) $('pickerSource').value = selectedSource;
      renderPicker();
    }).finally(() => { if (view.requests.get(owner) === request) view.requests.delete(owner); });
    return request.promise;
  }
  async function loadPickerTeams(view) {
    const project = view.edit ? state.chat?.project_id : $('newProject').value;
    const serial = ++view.teamRequest;
    const data = await api('api/team/presets?' + new URLSearchParams({project_id:project || ''}));
    if (picker !== view || serial !== view.teamRequest) return;
    view.teams = [{mode:'auto',name:'自动配置'}, ...(data.presets || []).map(r => ({...r,mode:'preset'})), ...(data.history || []).map(r => ({...r,mode:'history'}))];
    renderPicker();
  }
  async function loadPickerCatalog(refresh = false) {
    const view = picker, kind = $('pickerKind').value, sourceId = $('pickerSource').value;
    const serial = ++view.loading;
    const sources = pickerSources().filter(p => p.configured !== false && (!sourceId || p.id === sourceId) && (refresh || sourceId || (p.kind === 'cli' && !p.models_loaded) || !sourceModels(view,p).length || p.id === view.route?.provider));
    const requests = [...new Map(sources.map(p => [catalogOwner(p),p])).values()].map(source => loadPickerSource(view,source,refresh));
    if (view.supportsTeams && (!kind || kind === 'team') && !sourceId && (!view.teams || refresh)) requests.push(loadPickerTeams(view));
    pickerStatus(requests.length ? '正在读取目录…' : '');
    $('pickerRefresh').disabled = refresh;
    const results = await Promise.allSettled(requests);
    if (picker !== view || serial !== view.loading) return;
    const failed = results.filter(r => r.status === 'rejected');
    pickerStatus(failed.length ? '部分目录读取失败，已保留现有选项。' + errorText(failed[0].reason) : '');
    $('pickerRefresh').disabled = false;
  }
  function togglePicker(open) {
    $('pickerPanel').hidden = !open;
    $('pickerToggle').setAttribute('aria-expanded',String(open));
    renderPicker();
    if (!open) return;
    const view = picker;
    if (state.bootstrap.providers.some(p => p.picker_filtered)) {
      api('api/bootstrap').then(boot => {
        if (picker !== view || view.dialog.open === false || $('pickerPanel').hidden || !Array.isArray(boot?.providers)) return;
        state.bootstrap = boot;
        view.catalogs.clear();
        const source = $('pickerSource').value;
        filterSources();
        if ([...$('pickerSource').options].some(o => o.value === source)) $('pickerSource').value = source;
        if (!view.edit && !view.dirty) view.route = defaultRoute(view);
        renderPicker();
      }).catch(() => {}).finally(() => {
        if (picker === view && view.dialog.open && !$('pickerPanel').hidden) loadPickerCatalog();
      });
    } else loadPickerCatalog();
    if (!view.modernGateway || view.frequencyRequested) return;
    view.frequencyRequested = true;
    api('api/model-frequencies').then(data => {
      if (picker !== view) return;
      for (const [p,m,n] of data.entries || []) view.frequencies.set(JSON.stringify([p,m]),n);
      renderPicker();
    }).catch(() => {});
  }
  function mountPicker(edit, expanded) {
    const chat = edit ? state.chat : null, dialog = $(edit ? 'chatDialog' : 'newDialog');
    picker = {edit, dialog, dirty:false, route:null, team:teamSelection(chat), catalogs:new Map(), requests:new Map(), frequencies:new Map(), teams:null, teamRequest:0, loading:0, limit:80};
    picker.initialTitle = edit ? $('editTitle').value.trim() : '';
    if ($('pickerAssist')) $('pickerAssist').checked = picker.initialAssist = Boolean(chat?.team_assist);
    picker.modernGateway = versionAtLeast(state.bootstrap.remote_version, '1.7.0');
    picker.supportsTeams = picker.modernGateway && versionAtLeast(state.bootstrap.version, '0.6.52');
    picker.route = chat?.provider && chat.model ? {provider:chat.provider,model:chat.model} : defaultRoute(picker);
    $(edit ? 'editPickerSlot' : 'newPickerSlot').append($('modelPicker'));
    $('modelPicker').disabled = edit && (isRunning() || chat?.origin === 'delegation');
    $('pickerKind').value = $('pickerFamily').value = $('pickerSearch').value = '';
    $('pickerKind').querySelector('[value="team"]').hidden = !picker.supportsTeams;
    $('pickerRefresh').hidden = !picker.modernGateway;
    filterSources(); pickerStatus('');
    togglePicker(expanded || !picker.route);
    const preferred = state.bootstrap.providers.find(p => p.id === state.bootstrap.default_provider);
    if (!edit && $('pickerPanel').hidden && preferred?.configured !== false && preferred?.kind === 'cli' && preferred.models_loaded === false) {
      const view = picker;
      loadPickerSource(view,preferred,false).catch(error => {
        if (view === picker && view.dialog.open && !view.dirty) $('newHint').textContent = '默认来源的完整目录暂不可用。' + errorText(error);
      });
    }
  }
  function openNew() {
    const boot = state.bootstrap; if (!boot || !state.connected) return;
    $('newProject').replaceChildren(); projectOptions($('newProject'));
    if (state.project || state.chat?.project_id) $('newProject').value = state.project || state.chat.project_id;
    $('newTitle').value = ''; $('newHint').textContent = ''; $('newDialog').showModal(); pushLayer('dialog'); mountPicker(false, false);
  }
  async function createChat(event) {
    event.preventDefault(); if (state.busy || !state.connected) return;
    if (!picker.route) { $('newHint').textContent = '请选择已配置来源的模型。'; togglePicker(true); return; }
    const team = picker.team, body = { project_id: $('newProject').value, ...picker.route, title: $('newTitle').value.trim() || '新对话' };
    state.busy = true; $('create').disabled = true; renderControls();
    try {
      const {chat} = await api('api/chats', body);
      let selectionError;
      if (!team && wantsDirector()) {
        try { Object.assign(chat,await setDirector(chat.id,true)); }
        catch (error) { selectionError = error; }
      } else if (team) {
        try { chat.team_selection = await saveTeamSelection(chat.id, team); }
        catch (error) { selectionError = error; }
      }
      $('newDialog').close(); state.chats.unshift(chat); state.cached ||= {}; state.cached.chatData ||= {}; state.cached.chatData[chat.id] = chat;
      chooseChat(chat.id);
      if (selectionError) toast('会话已创建，协作选项待核对。' + errorText(selectionError), () => openChatSettings());
    }
    catch (error) { $('newHint').textContent = errorText(error); }
    finally { state.busy = false; $('create').disabled = false; renderControls(); }
  }
  function finite(value) { return (typeof value === 'number' || typeof value === 'string' && value.trim() !== '') && Number.isFinite(Number(value)) ? Number(value) : null; }
  function usageSummary(usage) {
    const value = key => { const n = finite(usage[key]); if (n !== null) return n.toLocaleString('zh-CN'); const known = finite(usage.known_totals?.[key]); return known !== null && finite(usage.reported_requests?.[key]) > 0 ? known.toLocaleString('zh-CN') + '（已报告部分）' : '未报告'; };
    return `Token · 输入 ${value('input_tokens')} · 输出 ${value('output_tokens')} · 缓存读取 ${value('cache_read_tokens')}`;
  }
  function showSettings(tab = state.settingsTab) {
    saveDraft(); if (state.view !== 'settings') { state.messageScroll = $('messages').scrollTop; pushLayer('settings'); }
    state.view = 'settings'; state.settingsTab = tab; storage.write('settingsTab', tab);
    $('token').value = ''; $('token').placeholder = state.token ? '已保存；输入新口令可更换' : '连接口令';
    $('serviceAddress').textContent = BASE.href;
    $('installedAppVersion').textContent = $('updateInstalledApp').textContent = APP_VERSION || '旧版或无法识别（非界面版本）';
    $('installedWebVersion').textContent = $('updateInstalledWeb').textContent = WEB_VERSION;
    for (const button of document.querySelectorAll('[data-settings-tab]')) {
      const active = button.dataset.settingsTab === tab; button.toggleAttribute('aria-current', active); if (active) button.setAttribute('aria-current', 'page');
      $('settings-' + button.dataset.settingsTab).hidden = !active;
    }
    renderControls();
    if (tab === 'connection') renderNotify();
    if (tab === 'reading') renderReading();
    if (tab === 'processes') loadProcesses();
    if (tab === 'quota') loadQuota(false);
  }
  function renderReading() {
    const prefs = readingPrefs();
    for (const button of document.querySelectorAll('[data-reading-size]')) button.setAttribute('aria-pressed', String(button.dataset.readingSize === prefs.size));
    for (const button of document.querySelectorAll('[data-reading-font]')) button.setAttribute('aria-pressed', String(button.dataset.readingFont === prefs.font));
  }
  function setReading(change) {
    const prefs = { ...readingPrefs(), ...change };
    try { localStorage.setItem(READING_KEY, JSON.stringify(prefs)); } catch { /* private mode: still applies for this page */ }
    applyReading(prefs); renderReading();
  }
  function closeSettings(fromHistory = false) {
    if (state.view !== 'settings') return;
    state.view = 'chat'; renderControls(); renderList(); if (!fromHistory) popLayer('settings');
    requestAnimationFrame(() => { $('messages').scrollTop = state.messageScroll; });
  }
  function factRow(list, name, value, detail) {
    const row = element('div', 'process-row'); row.append(element('strong', '', name), element('span', '', value)); if (detail) row.append(element('small', '', detail)); list.append(row);
  }
  function renderProcesses() {
    const data = state.processData, list = $('processList'), runs = $('processRuns'); list.replaceChildren(); runs.replaceChildren();
    if (!data) { list.append(element('p', 'hint', '尚无进程状态。')); return; }
    const workbench = data.workbench || {}, bridge = data.bridge || {}, gateway = data.gateway || {};
    const pid = value => Number.isInteger(value) && value > 0 ? `PID ${value}` : 'PID 未提供';
    factRow(list, 'MW 后台', workbench.connected ? (workbench.busy ? '已连接 · 正在工作' : '已连接 · 空闲') : '未连接', [workbench.version ? '版本 ' + workbench.version : '', workbench.connected ? pid(workbench.pid) : workbench.error || '', workbench.stale ? '源码有更新，后台尚未重新加载' : ''].filter(Boolean).join(' · '));
    factRow(list, '遥控网关', '本次请求已连接', ['版本 ' + (gateway.version || '未知'), pid(gateway.pid), finite(gateway.uptime_seconds) !== null ? '运行 ' + Math.floor(Number(gateway.uptime_seconds) / 60) + ' 分钟' : ''].filter(Boolean).join(' · '));
    for (const [key, title] of [['supervisor', '连接守护'], ['tunnel', 'SSH 通道']]) {
      const item = bridge[key] || {};
      factRow(list, title, bridge.stale ? '心跳已过期 · 状态待核实' : item.running === true ? '运行中' : item.running === false ? '未运行' : '状态未知', [pid(item.pid), bridge.heartbeat_at ? '心跳 ' + date(bridge.heartbeat_at) : '未收到心跳'].join(' · '));
    }
    for (const run of data.runs || []) {
      const button = element('button', 'chat-row'); button.type = 'button'; button.append(element('strong', '', run.title || '执行中的会话'), element('span', 'status-pill ' + (run.waiting ? 'waiting' : 'running'), run.waiting ? '等你回答' : '执行中'));
      button.addEventListener('click', () => { closeSettings(); chooseChat(run.id || run.chat_id); }); runs.append(button);
    }
    if (!(data.runs || []).length) runs.append(emptyBlock(workbench.connected ? '本次读取没有执行中的会话。' : '电脑未连接，无法确认活动会话。', '', 'chat'));
  }
  async function loadProcesses() {
    if (state.processBusy) return;
    if (!state.token) { $('processStatus').textContent = '请先在连接页配置口令。'; return; }
    state.processBusy = true; $('refreshProcesses').disabled = true; $('processStatus').textContent = '正在读取 MW 相关进程…';
    if (!state.processData) $('processList').replaceChildren(skeletonProcesses());
    const generation = state.generation;
    try { const data = await api('api/remote/status'); if (generation !== state.generation) return; state.processData = data; renderProcesses(); $('processStatus').textContent = `读取时间 ${date(data.checked_at) || '未知'} · 仅展示此时状态`; }
    catch (error) {
      if (generation === state.generation) {
        $('processStatus').textContent = errorText(error) + (state.processData ? ' · 上次结果' : '');
        if (!state.processData) $('processList').replaceChildren();
      }
    }
    finally { state.processBusy = false; $('refreshProcesses').disabled = false; }
  }
// QUOTA_MODEL_START 额度视图模型：电脑端与手机端逐字共用（tests 校验一致），只整理展示，不改变账户归属。
// 同一站点的账户放进一组；账户级余额、已用、总额完全一致的读数合并为一行显示，不相加。
const mwQuota = (() => {
  const num = value => (typeof value === 'number' || (typeof value === 'string' && value.trim() !== '')) && Number.isFinite(Number(value)) ? Number(value) : null;
  const clamp = value => Math.max(0, Math.min(1, value));
  const money = value => value && typeof value === 'object' && num(value.amount) !== null ? {amount: num(value.amount), unit: String(value.unit || '')} : null;
  const sameMoney = (a, b) => (!a && !b) || !!(a && b && a.amount === b.amount && a.unit === b.unit);
  const WINDOW_ADAPTERS = ['kimi_code', 'agy', 'codex'];
  const SITES = {'openai.com': 'OpenAI', 'deepseek.com': 'DeepSeek', '4router.net': '4Router', 'micuapi.ai': '米醋API', 'kimi.com': 'Kimi',
    'moonshot.cn': 'Moonshot', 'anthropic.com': 'Anthropic', 'x.ai': 'xAI', 'openrouter.ai': 'OpenRouter', 'zhiqiao.ai': '智桥'};
  const siteName = host => { const domain = host.split('.').slice(-2).join('.'); return SITES[domain] || domain; };
  const level = ratio => ratio === null ? 'unknown' : ratio <= 0.1 ? 'low' : ratio <= 0.3 ? 'warn' : 'ok';
  const time = value => { const t = value ? new Date(value).getTime() : NaN; return Number.isFinite(t) ? t : null; };
  function hostOf(account) {
    const host = String(account.host || account.result?.host || '').toLowerCase().replace(/:\d+$/, '').replace(/^www\./, '');
    return host.endsWith('.4router.net') ? '4router.net' : host;
  }
  // "Micu · Claude"、"Micu · Grok" → 前缀 Micu，名称 Claude、Grok。
  function names(labels) {
    const parts = labels.map(label => String(label).split(' · ')), first = parts[0]?.[0];
    if (labels.length > 1 && parts.every(p => p.length > 1 && p[0] === first)) return {prefix: first, names: parts.map(p => p.slice(1).join(' · '))};
    return {prefix: '', names: labels.map(String)};
  }
  function estimateOf(value) {
    if (!value || typeof value !== 'object') return null;
    if (value.error) return {error: String(value.error)};
    const balance = money(value.balance), total = money(value.total);
    return {balance, used: money(value.used), total, period: value.period === 'grant' ? 'grant' : 'monthly', resetAt: value.reset_at || '', since: value.since || '', requests: num(value.requests),
      note: String(value.note || ''), unpriced: Array.isArray(value.unpriced) ? value.unpriced.map(String) : [],
      ratio: balance && total && total.amount > 0 ? clamp(balance.amount / total.amount) : null};
  }
  function reading(account) {
    const result = account.result && typeof account.result === 'object' ? account.result : null;
    const members = Array.isArray(account.members) ? account.members : [];
    const owners = members.filter(m => !m.alias), aliases = members.filter(m => m.alias);
    const probeIds = (account.probe_ids?.length ? account.probe_ids : account.ids || []).map(String);
    const base = {accounts: [account], result, labels: (owners.length ? owners : members).map(m => String(m.label || m.id)),
      aliases: aliases.map(m => String(m.label || m.id)), probeIds, checkedAt: result?.checked_at || account.checked_at || '',
      stale: !!(result?.stale || account.stale), estimate: estimateOf(result?.estimate), adapter: String(account.adapter || result?.adapter || ''),
      note: String(result?.note || ''), error: String(result?.error || ''), extra: Array.isArray(result?.extra) ? result.extra.map(String) : [],
      link: typeof result?.link === 'string' && /^https:\/\//.test(result.link) ? result.link : ''};
    if (!result) return {...base, kind: 'idle', state: 'idle', ratio: null};
    if (result.status === 'ok' && (result.kind === 'windows' || (Array.isArray(result.windows) && result.windows.length && !result.balance))) {
      const windows = (result.windows || []).map(w => { const r = num(w.remaining); return {group: String(w.group || ''), name: String(w.name || '额度'), ratio: r === null ? null : clamp(r), resetAt: w.reset_at || ''}; });
      if (new Set(windows.map(w => w.group)).size <= 1) for (const w of windows) w.group = ''; // 单一分组不另起标题
      const known = windows.filter(w => w.ratio !== null), worst = known.length ? known.reduce((a, b) => b.ratio < a.ratio ? b : a) : null;
      return {...base, kind: 'windows', state: 'ok', windows, worst, ratio: worst ? worst.ratio : null};
    }
    if (result.status === 'ok') {
      const balance = money(result.balance), used = money(result.used), total = money(result.total);
      const scope = String(result.scope || (result.kind === 'token_only' ? 'token' : ''));
      // 中转站与 DeepSeek 都是充多少用多少：总额只是累计充值，不按百分比提醒。
      if (balance) return {...base, kind: 'balance', state: 'ok', balance, used, total, scope, ratio: null};
      if (used) return {...base, kind: 'used', state: 'ok', used, usedLabel: String(result.used_label || ''), scope, ratio: null};
      return {...base, kind: 'unknown', state: 'ok', ratio: null};
    }
    const state = result.status === 'unsupported' ? 'unsupported' : result.status === 'unauthorized' ? 'unauthorized' : 'error';
    const usable = base.estimate && !base.estimate.error && base.estimate.balance;
    return {...base, kind: usable ? 'estimate' : 'unavailable', state, webOnly: result.kind === 'web_only', ratio: usable ? base.estimate.ratio : null};
  }
  // 只在账户级余额三项完全相同时合并显示；读数不同就分行，避免把不同钱包当成一个。
  const mergeable = (a, b) => a.kind === 'balance' && b.kind === 'balance' && a.scope === 'account' && b.scope === 'account' &&
    sameMoney(a.balance, b.balance) && sameMoney(a.used, b.used) && sameMoney(a.total, b.total) && !a.estimate && !b.estimate;
  function merge(into, other) {
    into.accounts.push(...other.accounts); into.labels.push(...other.labels); into.aliases.push(...other.aliases);
    for (const id of other.probeIds) if (!into.probeIds.includes(id)) into.probeIds.push(id);
    if ((time(other.checkedAt) || 0) > (time(into.checkedAt) || 0)) into.checkedAt = other.checkedAt;
    into.stale = into.stale || other.stale;
  }
  function percent(ratio) { return Math.round(ratio * 100) + '%'; }
  function build(data) {
    const accounts = Array.isArray(data?.accounts) ? data.accounts : [], groups = [], index = {};
    for (const account of accounts) {
      const item = reading(account), host = hostOf(account);
      const windowed = item.kind === 'windows' || WINDOW_ADAPTERS.includes(item.adapter);
      const key = windowed || !host || item.adapter === 'laozhang_image' ? 'account|' + item.probeIds.join(',') : 'host|' + host;
      let group = groups[index[key]];
      if (!group) { index[key] = groups.length; group = {key, host, section: windowed ? 'windows' : 'wallets', readings: []}; groups.push(group); }
      const twin = group.readings.find(existing => mergeable(existing, item));
      if (twin) merge(twin, item); else group.readings.push(item);
    }
    const attention = [], counts = {groups: groups.length, readings: 0, ok: 0, failed: 0, unsupported: 0, idle: 0, stale: 0};
    for (const group of groups) {
      const labels = group.readings.flatMap(r => r.labels), split = names(labels);
      group.title = group.readings.flatMap(r => r.accounts).map(a => a.result?.site).find(Boolean) || split.prefix || (labels.length === 1 ? labels[0] : group.host ? siteName(group.host) : '') || '账户';
      group.names = split.prefix ? split.names : labels;
      group.aliases = group.readings.flatMap(r => r.aliases);
      group.probeIds = [...new Set(group.readings.flatMap(r => r.probeIds))];
      group.checkedAt = group.readings.map(r => r.checkedAt).sort((a, b) => (time(b) || 0) - (time(a) || 0))[0] || '';
      for (const r of group.readings) {
        r.names = split.prefix ? r.labels.map(l => l.replace(split.prefix + ' · ', '')) : r.labels;
        const imageAlert = r.adapter === 'laozhang_image' && r.kind === 'balance' && r.result.low_balance === true;
        r.level = r.state === 'error' || r.state === 'unauthorized' ? 'error' : imageAlert ? 'low' : level(r.ratio);
        counts.readings++;
        if (r.state === 'ok') counts.ok++; else if (r.state === 'unsupported') counts.unsupported++; else if (r.state === 'idle') counts.idle++; else counts.failed++;
        if (r.stale) counts.stale++;
      }
      const order = {error: 0, low: 1, warn: 2, ok: 3, unknown: 4};
      group.level = group.readings.map(r => r.level).sort((a, b) => order[a] - order[b])[0] || 'unknown';
      group.stale = group.readings.some(r => r.stale);
      for (const r of group.readings) {
        const who = group.title + (group.readings.length > 1 ? ' · ' + r.names.join('、') : '');
        if (r.level === 'error') attention.push({level: 'error', key: group.key, text: who + (r.state === 'unauthorized' ? ' 需要重新登录或验证' : ' 查询失败')});
        else if (r.adapter === 'laozhang_image' && r.level === 'low') {
          const n = num(r.result.remaining_images);
          const label = n === null ? '账户余额不足' : '约还能生成 ' + n + ' 张';
          attention.push({level: 'low', key: group.key, text: who + ' ' + label + (r.stale ? '（旧缓存）' : '')});
        } else if (r.level === 'low' || r.level === 'warn') {
          const what = r.kind === 'windows' ? [r.worst.group, r.worst.name].filter(Boolean).join(' ') + ' 剩 ' : r.kind === 'estimate' ? '估算剩 ' : '余额剩 ';
          attention.push({level: r.level, key: group.key, text: who + ' ' + what + percent(r.ratio)});
        }
      }
    }
    // 过期缓存只提醒一次：一组写名字，多组合并成一条。
    const stale = groups.filter(g => g.stale && !attention.some(a => a.key === g.key));
    if (stale.length === 1) attention.push({level: 'stale', key: stale[0].key, text: stale[0].title + ' 缓存已过期'});
    else if (stale.length > 1) attention.push({level: 'stale', key: stale[0].key, text: stale.length + ' 组账户的缓存已过期，建议全部刷新'});
    const rank = {error: 0, low: 1, warn: 2, stale: 3};
    attention.sort((a, b) => rank[a.level] - rank[b.level]);
    const sections = [{key: 'windows', title: '订阅窗口', groups: groups.filter(g => g.section === 'windows')},
      {key: 'wallets', title: '余额与用量', groups: groups.filter(g => g.section === 'wallets')}].filter(s => s.groups.length);
    return {updatedAt: data?.updated_at || '', busy: !!data?.busy, sections, groups, attention, counts};
  }
  const pad = n => String(n).padStart(2, '0');
  const format = {
    money(value) {
      const m = money(value); if (!m) return '—';
      const symbol = {CNY: '¥', USD: '$', EUR: '€'}[m.unit] || '';
      const text = m.amount.toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
      return symbol ? symbol + text : text + (m.unit ? ' ' + m.unit : '');
    },
    percent,
    // 今天 11:47 / 昨天 11:47 / 11-14 11:47
    when(value, now = Date.now()) {
      const t = time(value); if (t === null) return '';
      const d = new Date(t), today = new Date(now); today.setHours(0, 0, 0, 0);
      const clock = pad(d.getHours()) + ':' + pad(d.getMinutes()), day = Math.floor((today.getTime() - new Date(d).setHours(0, 0, 0, 0)) / 86400000);
      return day === 0 ? clock : day === 1 ? '昨天 ' + clock : (d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + clock;
    },
    // 重置时间：45 分钟后重置 / 3 小时后重置 / 4 天后重置
    until(value, now = Date.now()) {
      const t = time(value); if (t === null) return '';
      const minutes = Math.round((t - now) / 60000);
      if (minutes <= 0) return '已过重置时间';
      if (minutes < 60) return minutes + ' 分钟后重置';
      if (minutes < 48 * 60) return Math.round(minutes / 60) + ' 小时后重置';
      return Math.round(minutes / 1440) + ' 天后重置';
    },
    absolute(value) { const t = time(value); if (t === null) return ''; const d = new Date(t); return (d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes()); },
    stateText: {unsupported: '无查询接口', unauthorized: '验证失败', error: '查询失败', idle: '尚未查询'},
  };
  return {build, format, level};
})();
// QUOTA_MODEL_END
  const QF = mwQuota.format;
  function quotaBar(ratio, label) {
    const bar = element('span', 'quota-bar'), fill = element('span'); fill.style.width = (ratio * 100).toFixed(1) + '%'; bar.append(fill);
    bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', label); bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100'); bar.setAttribute('aria-valuenow', String(Math.round(ratio * 100)));
    return bar;
  }
  function quotaFigure(label, value, sub, ratio, level) {
    const box = element('div', 'quota-figure'); box.dataset.level = level;
    box.append(element('span', 'quota-figure-label', label));
    const main = element('div', 'quota-figure-main'); main.append(element('span', 'quota-number', value));
    if (ratio !== null && ratio !== undefined) main.append(element('span', 'quota-ratio', '剩 ' + QF.percent(ratio)));
    box.append(main);
    if (ratio !== null && ratio !== undefined) box.append(quotaBar(ratio, label + '剩余比例'));
    if (sub) box.append(element('span', 'quota-figure-sub', sub));
    return box;
  }
  function quotaReading(group, reading) {
    const box = element('div', 'quota-reading'); box.dataset.level = reading.level;
    if (group.readings.length > 1) box.append(element('div', 'quota-reading-name', reading.names.join('、')));
    if (reading.kind === 'windows') {
      if (!reading.windows.length) box.append(element('p', 'quota-unavailable', '窗口额度未知'));
      let heading = '';
      for (const item of reading.windows) {
        if (item.group && item.group !== heading) { heading = item.group; box.append(element('div', 'quota-window-group', heading)); }
        const row = element('div', 'quota-window'); row.dataset.level = mwQuota.level(item.ratio);
        row.append(element('span', '', item.name), element('strong', '', item.ratio === null ? '剩余未知' : '剩 ' + QF.percent(item.ratio)));
        if (item.ratio !== null) row.append(quotaBar(item.ratio, (item.group ? item.group + ' ' : '') + item.name + '剩余额度'));
        row.append(element('small', '', item.resetAt ? QF.until(item.resetAt) + ' · ' + QF.absolute(item.resetAt) : '重置时间未知'));
        box.append(row);
      }
    } else if (reading.kind === 'balance') box.append(quotaFigure(reading.scope === 'token' ? '该令牌余额' : '余额', QF.money(reading.balance), reading.used ? '累计已用 ' + QF.money(reading.used) : '', reading.ratio, reading.level));
    else if (reading.kind === 'used') box.append(quotaFigure(reading.usedLabel || (reading.scope === 'token' ? '该令牌已用' : '已用'), QF.money(reading.used), '', null, reading.level));
    else if (reading.kind === 'unknown') box.append(element('p', 'quota-unavailable', '余额未知'));
    else {
      box.append(element('span', 'quota-badge', reading.webOnly ? '余额仅网页可见' : QF.stateText[reading.state] || '查询失败'));
      if (reading.kind === 'estimate') { const e = reading.estimate, sub = (e.period === 'grant' ? '起始以来已用 ' : '本期已用 ') + QF.money(e.used) + (e.period === 'grant' ? ' / 一次性 ' : ' / 每月 ') + QF.money(e.total); box.append(quotaFigure('本机估算', '≈' + QF.money(e.balance), sub + (e.resetAt ? ' · ' + QF.until(e.resetAt) : ''), e.ratio, reading.level)); }
    }
    if (reading.kind !== 'estimate' && reading.estimate) {
      const e = reading.estimate, sub = (e.period === 'grant' ? '起始以来已用 ' : '本期已用 ') + QF.money(e.used) + (e.period === 'grant' ? ' / 一次性 ' : ' / 每月 ') + QF.money(e.total);
      box.append(e.error ? element('p', 'quota-error', '本机估算失败：' + e.error) : quotaFigure('本机估算', '≈' + QF.money(e.balance), sub, e.ratio, mwQuota.level(e.ratio)));
    }
    if (reading.estimate && !reading.estimate.error) {
      const e = reading.estimate;
      if (e.note) box.append(element('p', 'quota-note', e.note));
      if (e.unpriced.length) box.append(element('p', 'quota-note', '未计价：' + e.unpriced.join('、')));
    }
    if (reading.error) box.append(element('p', 'quota-error', reading.error));
    for (const line of [...reading.extra, (reading.error || reading.kind === 'estimate') ? '' : reading.note].filter(Boolean)) box.append(element('p', 'quota-note', line));
    return box;
  }
  // 每张卡独立刷新：各自记录在查的来源，先查完的先显示，慢的不挡别的卡；电脑端按来源去重，同一来源不会查两遍。
  // 收起的卡片与电脑端共用（保存在电脑上）：不随「全部刷新」查询，也不显示读数和报错。
  function quotaRefreshing(ids) { const remote = state.quotaData?.refreshing || []; return ids.some(id => state.quotaPending.has(id) || remote.includes(id)); }
  function quotaFolded(group) { return state.quotaCollapsed.has(group.key); }
  function quotaBusySync() { state.quotaBusy = state.quotaLoading || state.quotaPending.size > 0; }
  function acceptQuota(data) {
    if (!data || !Array.isArray(data.accounts)) return;
    // 并行刷新可能乱序返回：旧快照不覆盖新快照（旧版电脑端没有 revision 时照常接收）。
    const current = state.quotaData?.revision;
    if (typeof current === 'number' && typeof data.revision === 'number' && data.revision < current) return;
    state.quotaData = data;
    // 正在保存的收起/展开比任何已在路上的快照都新。
    if (Array.isArray(data.collapsed) && !state.quotaFolding) state.quotaCollapsed = new Set(data.collapsed.map(String));
  }
  function quotaFoldButton(group, folded) {
    const button = element('button', 'quota-fold', folded ? '展开' : '收起'); button.type = 'button'; button.disabled = !state.token;
    button.setAttribute('aria-expanded', String(!folded)); button.setAttribute('aria-label', (folded ? '展开 ' : '收起 ') + group.title);
    button.title = folded ? '展开后可查询，并随全部刷新一起查询' : '收起后不随全部刷新查询，也不显示报错';
    button.addEventListener('click', () => toggleQuotaFold(group.key, !folded));
    return button;
  }
  function quotaCard(group) {
    const card = element('article', 'quota-card'); card.dataset.key = group.key;
    const head = element('div', 'quota-card-head'), title = element('div'), actions = element('div', 'quota-card-actions');
    title.append(element('h3', '', group.title));
    const subtitle = group.names.join('、'); if (subtitle && subtitle !== group.title) title.append(element('p', 'hint', subtitle));
    if (quotaFolded(group)) {
      // 收起：只留一行，不显示读数与报错，也不随全部刷新。
      card.classList.add('is-collapsed'); card.dataset.level = 'folded';
      actions.append(quotaFoldButton(group, true)); head.append(title, actions); card.append(head);
      const checked = QF.when(group.checkedAt);
      card.append(element('div', 'quota-meta', '已收起 · 不随全部刷新' + (checked ? ' · 上次 ' + checked : '')));
      return card;
    }
    card.dataset.level = group.level;
    const refreshing = quotaRefreshing(group.probeIds), idle = group.readings.every(r => r.state === 'idle');
    const refresh = element('button', '', refreshing ? '查询中…' : idle ? '查询' : '刷新'); refresh.type = 'button'; refresh.disabled = refreshing || !state.token;
    if (refreshing) refresh.setAttribute('aria-busy', 'true');
    refresh.setAttribute('aria-label', '刷新 ' + group.title); refresh.addEventListener('click', () => loadQuota(true, group.probeIds));
    actions.append(quotaFoldButton(group, false), refresh); head.append(title, actions); card.append(head);
    for (const reading of group.readings) card.append(quotaReading(group, reading));
    const meta = element('div', 'quota-meta'), checked = QF.when(group.checkedAt);
    meta.append(element('span', group.stale ? 'quota-stale' : '', idle ? '尚未查询' : (checked ? checked + ' 查询' : '查询时间未知') + (group.stale ? ' · 旧缓存，建议刷新' : '')));
    const merged = group.readings.find(r => r.accounts.length > 1);
    if (merged) meta.append(element('span', '', merged.accounts.length + ' 个来源读数一致，合并显示'));
    card.append(meta);
    if (group.aliases.length) { const details = element('details', 'quota-members'); details.append(element('summary', '', group.aliases.length + ' 个 CLI 引用共用此额度'), element('p', '', group.aliases.join('、'))); card.append(details); }
    return card;
  }
  // 「需要留意」不含收起的卡片：它们的报错和旧缓存是用户主动收起的。
  function quotaAttentionItems(model) {
    const items = model.attention.filter(item => item.level !== 'stale' && !state.quotaCollapsed.has(item.key));
    const stale = model.groups.filter(g => g.stale && !quotaFolded(g) && !items.some(a => a.key === g.key));
    if (stale.length === 1) items.push({ level: 'stale', key: stale[0].key, text: stale[0].title + ' 缓存已过期' });
    else if (stale.length > 1) items.push({ level: 'stale', key: stale[0].key, text: stale.length + ' 组账户的缓存已过期，建议全部刷新' });
    return items;
  }
  function renderQuota() {
    const list = $('quotaList'), model = mwQuota.build(state.quotaData || {}); list.replaceChildren();
    const folded = model.groups.filter(quotaFolded).length, all = $('refreshQuota');
    all.disabled = state.quotaAll || !state.token; all.textContent = state.quotaAll ? '查询中…' : '全部刷新';
    if (state.quotaAll) all.setAttribute('aria-busy', 'true'); else all.removeAttribute('aria-busy');
    const updated = QF.when(model.updatedAt);
    $('quotaUpdated').textContent = (updated ? '最近查询 ' + updated + ' · ' + model.counts.groups + ' 组账户' : state.quotaData ? '尚无查询时间' : '尚未读取') + (folded ? '（' + folded + ' 组已收起）' : '');
    const strip = $('quotaAttention'), attention = quotaAttentionItems(model); strip.replaceChildren(); strip.hidden = !attention.length;
    if (attention.length) strip.append(element('span', 'quota-attention-title', '需要留意'));
    for (const item of attention) {
      const chip = element('button', 'quota-chip', item.text); chip.type = 'button'; chip.dataset.level = item.level;
      chip.addEventListener('click', () => { const card = list.querySelector('[data-key="' + CSS.escape(item.key) + '"]'); if (!card) return; card.scrollIntoView({ block: 'center', behavior: 'smooth' }); card.classList.remove('quota-flash'); void card.offsetWidth; card.classList.add('quota-flash'); });
      strip.append(chip);
    }
    for (const section of model.sections) {
      const block = element('section', 'quota-section'); block.setAttribute('aria-label', section.title);
      block.append(element('h3', 'quota-section-title', section.title));
      // 收起的卡片排在本组末尾，展开的留在上面。
      const grid = element('div', 'quota-grid'); for (const group of [...section.groups.filter(g => !quotaFolded(g)), ...section.groups.filter(quotaFolded)]) grid.append(quotaCard(group));
      block.append(grid); list.append(block);
    }
    if (!model.groups.length) {
      if (state.quotaBusy) list.append(skeletonQuota());
      else list.append(emptyBlock(state.quotaData ? '暂无账户额度记录。' : '尚未读取额度缓存。', '点击右上角「全部刷新」从来源查询当前额度。', 'sync'));
    }
  }
  // 有卡片在查（本机发起，或电脑上另一次刷新）且额度页在前台时轮询缓存，让先查完的来源先显示。
  function quotaPolling() {
    const active = () => state.quotaPending.size > 0 || (state.quotaData?.refreshing || []).length > 0;
    const showing = () => state.view === 'settings' && state.settingsTab === 'quota' && visible() &&
      !suspended && !offline && !state.linkIssue?.auth && !!state.token;
    if (active() && showing() && !state.quotaPoll) {
      const generation = state.generation; let reading = false;
      state.quotaPoll = setInterval(async () => {
        if (!active() || !showing() || generation !== state.generation) { clearInterval(state.quotaPoll); state.quotaPoll = null; return; }
        if (reading) return; reading = true;
        try { const data = await api('api/quota'); if (generation === state.generation) { acceptQuota(data); renderQuota(); } } catch {} finally { reading = false; }
      }, 1500);
    } else if ((!active() || !showing()) && state.quotaPoll) { clearInterval(state.quotaPoll); state.quotaPoll = null; }
  }
  function quotaTargets() {
    const groups = mwQuota.build(state.quotaData || {}).groups, open = groups.filter(g => !quotaFolded(g));
    return { ids: [...new Set(open.flatMap(g => g.probeIds))], groups: open.length, folded: groups.length - open.length };
  }
  function quotaSummary(data, ids) {
    const accounts = (data?.accounts || []).filter(a => (a.ids || []).some(id => ids.includes(id)) || (a.probe_ids || []).some(id => ids.includes(id)));
    if (!accounts.length) return { text: '没有可刷新的来源。', failed: 0 };
    const counts = { ok: 0, failed: 0, unsupported: 0, idle: 0 };
    for (const account of accounts) { const status = account.result?.status; if (status === 'ok') counts.ok++; else if (status === 'unsupported') counts.unsupported++; else if (status === 'error' || status === 'unauthorized') counts.failed++; else counts.idle++; }
    return { failed: counts.failed, text: '刷新完成：' + counts.ok + ' 项成功' + (counts.failed ? '，' + counts.failed + ' 项失败' : '') + (counts.unsupported ? '，' + counts.unsupported + ' 项无查询接口' : '') + (counts.idle ? '，' + counts.idle + ' 项未查询' : '') + '。' };
  }
  async function loadQuota(refresh = false, ids) {
    if (!state.token) { $('quotaStatus').textContent = '请先在连接页配置口令。'; return; }
    const generation = state.generation, status = text => { if (generation === state.generation) $('quotaStatus').textContent = text; };
    if (!refresh) {
      if (state.quotaLoading) return;
      state.quotaLoading = true; quotaBusySync();
      if (!state.quotaPending.size) status('正在读取电脑上的缓存…');
      renderQuota();
      try { const data = await api('api/quota'); if (generation === state.generation) { acceptQuota(data); if (!state.quotaPending.size) status(''); } }
      catch (error) { status(errorText(error) + (state.quotaData ? ' · 上次结果' : '')); }
      finally { if (generation === state.generation) { state.quotaLoading = false; quotaBusySync(); renderQuota(); quotaPolling(); } }
      return;
    }
    const all = !ids?.length;
    if (all && state.quotaAll) return;
    if (all && !state.quotaData) { try { const data = await api('api/quota'); if (generation === state.generation) acceptQuota(data); } catch {} if (generation !== state.generation) return; }
    const plan = all ? quotaTargets() : { ids, groups: 1, folded: 0 };
    const targets = plan.ids.filter(id => !state.quotaPending.has(id));
    if (!targets.length) { status(all ? (plan.folded ? '没有展开的卡片需要刷新；' + plan.folded + ' 组收起的卡片不随全部刷新查询。' : '没有可刷新的来源。') : '这张卡片正在刷新。'); return; }
    for (const id of targets) state.quotaPending.add(id);
    if (all) state.quotaAll = true;
    quotaBusySync();
    status(all ? '正在并行刷新 ' + plan.groups + ' 组账户，先查完的先显示…' + (plan.folded ? '（跳过 ' + plan.folded + ' 组收起的卡片）' : '') : '正在刷新这张卡片；其他卡片可以同时刷新。');
    renderQuota(); quotaPolling();
    try {
      // 网关每次最多 64 个来源，多了分批并行。
      const chunks = []; for (let i = 0; i < targets.length; i += 60) chunks.push(targets.slice(i, i + 60));
      const answers = await Promise.all(chunks.map(part => api('api/quota', { action: 'refresh', ids: part })));
      if (generation !== state.generation) return;
      for (const data of answers) acceptQuota(data);
      const summary = quotaSummary(state.quotaData, targets), others = [...state.quotaPending].some(id => !targets.includes(id));
      const limited = answers.some(data => data.limited), busy = answers.some(data => data.busy && !data.limited);
      status(limited ? '同时查询的卡片过多，这次未查询；等其他卡片查完再刷新。' : summary.text + (all && plan.folded ? '已跳过 ' + plan.folded + ' 组收起的卡片。' : '') +
        (busy ? ' 部分来源正由电脑上的另一次查询处理，完成后自动显示。' : '') + (others ? ' 其他卡片仍在刷新…' : ''));
      if (!limited && !busy) toast(summary.failed ? '刷新完成，有 ' + summary.failed + ' 项失败' : '额度已刷新');
    } catch (error) {
      status((error.name === 'AbortError' ? '额度查询超时' : '额度刷新失败 · ' + errorText(error)) + (state.quotaData ? ' · 上次结果' : ''));
    } finally {
      if (generation === state.generation) {
        for (const id of targets) state.quotaPending.delete(id);
        if (all) state.quotaAll = false;
        quotaBusySync(); renderQuota(); quotaPolling();
      }
    }
  }
  async function toggleQuotaFold(key, fold) {
    if (!state.token) return;
    const generation = state.generation, previous = new Set(state.quotaCollapsed);
    if (fold) state.quotaCollapsed.add(key); else state.quotaCollapsed.delete(key);
    state.quotaFolding++; renderQuota(); buzz(8);
    try {
      const data = await api('api/quota', { action: 'collapse', key, collapsed: fold });
      if (generation !== state.generation) return;
      state.quotaCollapsed = new Set((data.collapsed || []).map(String));
      if (state.quotaData) state.quotaData.collapsed = [...state.quotaCollapsed];
    } catch (error) {
      if (generation !== state.generation) return;
      state.quotaCollapsed = previous;
      $('quotaStatus').textContent = (fold ? '收起' : '展开') + '未保存：' + errorText(error) + (error.status === 400 ? ' 电脑端 MW 需要更新后才能收起卡片。' : '');
    } finally { if (generation === state.generation) { state.quotaFolding--; renderQuota(); } }
  }
  function versionAtLeast(version, minimum) {
    if (!version) return false; const a = version.split('.').map(Number), b = minimum.split('.').map(Number);
    for (let i = 0; i < 3; i++) { if (a[i] !== b[i]) return a[i] > b[i]; } return true;
  }
  function checkUpdate() { return copyText($('mobileRelease').href); }
  async function refreshInterface() {
    if (state.updateBusy || state.busy || state.quotaBusy) { $('updateStatus').textContent = '请等待当前提交或查询结束，再更新界面。'; return; }
    state.updateBusy = true; $('refreshInterface').disabled = true; $('updateStatus').textContent = '正在拉取界面，草稿已保存…'; saveDraft(); persistCache();
    storage.write('resumeView', { view: 'settings', tab: 'updates', selected: state.selected, scroll: state.messageScroll });
    try {
      const response = await fetch(new URL('index.html', BASE), { cache: 'reload', credentials: 'omit', redirect: 'error' }); if (!response.ok) throw new Error('下载界面失败。');
      if ('serviceWorker' in navigator) {
        const registration = await navigator.serviceWorker.getRegistration(BASE.href);
        if (registration) {
          await registration.update();
          if (registration.installing) await new Promise(resolve => { const worker = registration.installing; let timer = setTimeout(resolve, 5000); worker.addEventListener('statechange', () => { if (['installed', 'redundant'].includes(worker.state)) { clearTimeout(timer); resolve(); } }); });
          if (registration.waiting) { const changed = new Promise(resolve => { const timer = setTimeout(resolve, 2000); navigator.serviceWorker.addEventListener('controllerchange', () => { clearTimeout(timer); resolve(); }, { once: true }); }); registration.waiting.postMessage({ type: 'SKIP_WAITING' }); await changed; }
        }
      }
      location.reload();
    } catch (error) { $('updateStatus').textContent = '界面更新未完成：' + errorText(error); state.updateBusy = false; $('refreshInterface').disabled = false; }
  }
  // An ordinary chat's director is independent of managed team selection. On
  // send the server reads the latest switch, including changes made on the PC.
  let director = null;
  const supportsDirector = () => versionAtLeast(state.bootstrap?.remote_version,'1.10.0') && versionAtLeast(state.bootstrap?.version,'0.6.74');
  const wantsDirector = () => !!$('pickerAssist') && !$('pickerAssistRow').hidden && $('pickerAssist').checked;
  const canDirect = () => supportsDirector() && !isCodex() && state.chat && state.chat.origin !== 'delegation'
    && !teamSelection(state.chat) && sendMode(state.chat) === 'full';
  const directorCurrent = d => d && director === d && d.chat_id === state.selected && canDirect()
    && d.model === state.chat.model && d.provider === state.chat.provider;
  function renderDirectorState() {
    const open = $('directorOpen');
    if (!open) return;
    open.hidden = !canDirect();
    const active = !!state.chat?.team_assist;
    open.dataset.enabled = String(active);
    open.setAttribute('aria-label', active ? '总监协作已开启，查看设置' : '总监协作已关闭，查看设置');
    open.disabled = state.busy || !state.connected || !state.chatReady;
    if (!director) return;
    const busy = open.disabled || director.saving || !!pendingRequest() || !directorCurrent(director);
    $('directorToggle').checked = active;
    $('directorToggle').disabled = busy || isRunning();
    $('directorSave').disabled = busy || !director.data;
    $('directorClose').disabled = !!director.saving;
    $('directorReload').disabled = !!director.saving || !state.connected;
    $('directorFields').inert = !!director.saving;
    $('directorState').textContent = !directorCurrent(director) ? '会话或模型已变化，请关闭并重新打开。'
      : pendingRequest() ? '请先返回会话核对上次提交结果。'
      : isRunning() ? '本轮已开始。模板修改下轮使用，结束后可以切换开关。'
      : active ? '已开启。发送时提供分工建议，不自动派单或限制费用。'
      : '开关已关闭。仅保存模板不会开启协作。';
  }
  async function setDirector(id,enabled) {
    const result = await api('api/chat/update',{id,team_assist:enabled});
    if (result.chat?.id !== id || result.chat.team_assist !== enabled) throw new Error('未能确认开关状态，请先同步。');
    return result.chat;
  }
  const directorCopy = value => JSON.parse(JSON.stringify(value));
  const directorChanged = d => !!d?.draft && JSON.stringify(d.draft) !== d.initial;
  const allowDirectorClose = () => !director?.saving && (!directorChanged(director) || confirm('放弃未保存的模板修改？'));
  function directorMessage(text, retry = false) {
    $('directorStatus').textContent = text;
    $('directorReload').hidden = !retry;
  }
  function directorAction(label,fn,cls='') {
    const button = element('button',cls,label);
    button.type = 'button'; button.onclick = fn;
    return button;
  }
  function directorSelect(container,label,id,options,value,change) {
    const box = element('label','director-field',label), select = element('select');
    if (id) select.id = id;
    for (const [key,name,disabled] of options) {
      const option = new Option(name,key); option.disabled = !!disabled;
      select.add(option);
    }
    select.value = value; select.onchange = () => change(select.value);
    box.append(select); container.append(box);
    return select;
  }
  function directorMembers(d,box,expanded=-1) {
    const {members} = d.draft, routes = d.data.routes;
    const byId = new Map(routes.map(r => [r.route_id,r]));
    const available = m => {
      const route = byId.get(m.route_id);
      return route?.available && (!m.effort || route.efforts.includes(m.effort));
    };
    const used = new Set(members.map(m => m.route_id));
    const free = routes.filter(r => r.available && !used.has(r.route_id));
    const heading = element('h3'), rows = element('div'), hint = element('p','hint');
    const count = () => {
      const n = members.filter(m => m.enabled && available(m)).length;
      heading.textContent = '调度成员 · ' + n + '/' + members.length;
      hint.textContent = n ? '按优先顺序排列。点开成员可更换模型、移动或停用。' : '没有可用成员，可添加模型或选择共同执行。';
    };
    count(); box.replaceChildren(heading,hint,rows);
    const redraw = index => {
      directorMembers(d,box,index);
      const target = box.querySelector('.director-member[open]>summary') || box.querySelector('#directorAdd');
      target?.focus({preventScroll:true}); target?.scrollIntoView({block:'nearest'});
    };
    const routeLabel = r => {
      const alias = r.provider === 'qoder_cli' && ({kmodel_latest:'Kimi',mmodel_latest:'MiniMax'})[r.model];
      return (r.provider_label || r.provider) + ' · ' + (alias ? alias+' ('+r.model+')' : r.model);
    };
    for (const [index,m] of members.entries()) {
      const row = element('details','director-member'), title = element('summary'), r = byId.get(m.route_id);
      const mark = () => {
        const name = r ? routeLabel(r) : m.route_id;
        title.replaceChildren(element('span','', (index+1)+'  '+name),
          element('small','',!m.enabled ? '已停用' : !available(m) ? '不可用' : EFFORT_LABELS[m.effort] || m.effort));
      };
      mark(); row.open = index === expanded; row.append(title); rows.append(row);
      if (!row.open) row.ontoggle = () => { if (row.open && row.childElementCount === 1) populate(); };
      else populate();
      function populate() {
        const controls = element('div','director-card');
        const enabled = element('label','switch-row','启用成员'), toggle = element('input');
        toggle.type = 'checkbox'; toggle.setAttribute('role','switch'); toggle.checked = m.enabled;
        toggle.onchange = () => { m.enabled = toggle.checked; mark(); count(); };
        enabled.append(toggle); controls.append(enabled);
        const choices = [[m.route_id,r ? routeLabel(r) : m.route_id], ...free.map(item => [item.route_id,routeLabel(item)])];
        directorSelect(controls,'来源和模型','',choices,m.route_id,value => {
          m.route_id = value; m.effort = ''; redraw(index);
        });
        const levels = [...new Set([...(r?.efforts || []),m.effort])].filter(Boolean);
        directorSelect(controls,'推理强度','',[['','来源默认'],...levels.map(v => [v,EFFORT_LABELS[v] || v,!r?.efforts.includes(v)])],
          m.effort,value => { m.effort = value; mark(); count(); }).disabled = !levels.length;
        const actions = element('div','director-actions');
        for (const [label,delta] of [['上移',-1],['下移',1]]) {
          const move = directorAction(label,() => {
            members.splice(index,1); members.splice(index+delta,0,m); redraw(index+delta);
          });
          move.disabled = index+delta < 0 || index+delta >= members.length; actions.append(move);
        }
        actions.append(directorAction('移除',() => { members.splice(index,1); redraw(-1); }));
        controls.append(actions); row.append(controls);
      }
    }
    if (free.length) directorSelect(box,'添加成员','directorAdd',[['','选择来源和模型…'],...free.map(r => [r.route_id,routeLabel(r)])],'',route_id => {
      if (route_id) { members.push({route_id,enabled:true,effort:''}); redraw(members.length-1); }
    });
  }
  function paintDirector(d,scope='chat',reset=false) {
    const data = d.data, root = $('directorFields'), grid = element('div','director-grid');
    d.scope = scope;
    const source = scope === 'chat' ? data.settings : data.global_settings;
    d.initial = JSON.stringify(source);
    const draft = d.draft = directorCopy(reset ? data.defaults : source);
    root.replaceChildren();
    const target = directorSelect(root,'保存范围','directorScope',[['chat',data.scope === 'chat' ? '仅本会话 · 已单独设置' : '仅本会话 · 当前跟随全局'],['global','全局 · 影响所有跟随的会话']],scope,value => {
      if (!allowDirectorClose()) { target.value = scope; return; }
      directorMessage(''); paintDirector(d,value);
    });
    const summary = element('p','director-summary'), guide = element('p');
    const explain = () => {
      const template = data.templates.find(t => t.id === draft.template);
      const policy = {auto:data.agent_policy.reason,external:'优先调度名单中的其他来源。',allow:'可按需使用总监自己的子代理。'};
      summary.textContent = [template?.description, draft.mode === 'coordinate' ? '总监调度和验收，成员执行。' : '总监也参与执行。',policy[draft.subagents]].join(' ');
      guide.textContent = template?.guide || '';
    };
    for (const [key,label,items] of [
      ['template','任务模板',data.templates.map(t => [t.id,t.name])],
      ['mode','运行模式',[['coordinate','仅统筹'],['participate','共同执行']]],
      ['budget','预算偏好',[['quality','完成度优先'],['balanced','平衡'],['save','节省优先']]],
      ['subagents','子代理',[['auto','按来源'],['external','优先外部成员'],['allow','按需自开']]]
    ]) directorSelect(grid,label,'director-'+key,items,draft[key],value => { draft[key] = value; explain(); });
    explain(); root.append(grid,summary);
    const note = element('label','director-field','补充偏好与预算'), input = element('textarea');
    input.id = 'directorNote'; input.rows = 2; input.maxLength = 500; input.value = draft.note;
    input.placeholder = '如关键结论独立复核，额外支出先问我';
    input.oninput = () => { draft.note = input.value; }; note.append(input); root.append(note);
    const members = element('section','director-members'); root.append(members); directorMembers(d,members);
    const help = element('details','director-help');
    help.append(element('summary','','协作方式与本轮建议'),
      element('p','','直接发要求时按当前会话工作。打开总监后，每轮附加建议。需要跟踪派工、预算和交付时，在模型列表中选托管项目组。'),
      guide,element('p','',data.guide),...data.tools.map(t => element('p','',t)));
    if (data.scope === 'chat' && scope === 'chat') {
      const follow = directorAction('跟随全局',() => {
        if (confirm('移除本会话的单独模板，改用全局设置？')) saveDirector(d,null);
      });
      follow.id = 'directorFollow'; root.append(follow);
    }
    const resetButton = directorAction('恢复推荐',() => {
      if (allowDirectorClose()) { paintDirector(d,scope,true); directorMessage('推荐值已填入，保存后生效。'); $('directorBody').scrollTop = 0; }
    });
    resetButton.id = 'directorReset'; root.append(resetButton,help);
    $('directorSave').hidden = false;
    $('directorSave').textContent = scope === 'chat' ? '保存到本会话' : '保存为全局';
    renderDirectorState();
  }
  async function openDirector() {
    if (!canDirect() || !state.chatReady || state.busy || !state.connected) return;
    const {provider,model} = state.chat;
    const params = {chat_id:state.selected,provider,model}, d = director = {...params};
    $('directorOwner').textContent = [providerName(selectedProvider()) || provider,model].join(' · ');
    $('directorFields').replaceChildren(); $('directorSave').hidden = true;
    directorMessage('读取模板和模型目录，首次可能需要几秒…');
    if (!$('directorDialog').open) { $('directorDialog').showModal(); pushLayer('dialog'); }
    $('directorBody').scrollTop = 0;
    renderDirectorState();
    try {
      const data = await api('api/team/director?' + new URLSearchParams(params));
      if (!directorCurrent(d)) return;
      d.data = data; paintDirector(d); directorMessage(''); $('directorBody').scrollTop = 0;
    } catch (error) { if (director === d) directorMessage(errorText(error),true); }
  }
  async function saveDirector(d,settings) {
    if (!directorCurrent(d) || !d.data || d.saving || state.busy || pendingRequest()) return;
    const {chat_id,provider,model,scope} = d;
    d.saving = true; renderDirectorState(); directorMessage('正在保存…');
    try {
      const data = await api('api/team/director',{chat_id,provider,model,scope,revision:d.data.revision,settings});
      if (!directorCurrent(d)) return;
      d.data = data; paintDirector(d,scope);
      directorMessage(scope === 'global' ? (data.scope === 'chat' ? '已保存。此会话仍使用单独模板。' : '已保存全局模板。')
        : settings ? '已保存到本会话。' : '已跟随全局。');
      $('directorBody').scrollTop = 0;
    } catch (error) { if (director === d) directorMessage(errorText(error),true); }
    finally { d.saving = false; renderControls(); }
  }
  if ($('directorOpen')) {
    $('directorOpen').onclick = openDirector;
    $('directorClose').onclick = () => { if (allowDirectorClose()) $('directorDialog').close(); };
    $('directorDialog').oncancel = event => { if (!allowDirectorClose()) event.preventDefault(); };
    $('directorReload').onclick = () => { if (allowDirectorClose()) openDirector(); };
    $('directorSave').onclick = () => saveDirector(director,director.draft);
    $('directorToggle').onchange = async event => {
      const d = director, enabled = event.target.checked;
      if (!directorCurrent(d) || d.saving || state.busy || isRunning() || pendingRequest()) return renderDirectorState();
      d.saving = true; renderDirectorState();
      try {
        const patch = await setDirector(d.chat_id,enabled);
        if (directorCurrent(d)) {
          state.chat = {...state.chat,team_assist:patch.team_assist}; saveDraftModel(true);
          directorMessage(enabled ? '已开启，模板修改需另存。' : '已关闭，保留原有模板。');
          $('directorBody').scrollTop = 0;
          sync(true);
        }
      } catch (error) { if (director === d) directorMessage(errorText(error),true); }
      finally { d.saving = false; renderControls(); }
    };
  }
  async function saveTeamSelection(chatId, team) {
    const result = await api('api/team/selection', {chat_id:chatId, selection:teamConfig(team)});
    return result.selection;
  }
  // 推理强度：按会话保存；agy 通过切换同系列模型变体调整。
  const EFFORT_LABELS = { '': '默认', none: '关闭', minimal: '最低', low: '低', medium: '中', high: '高', xhigh: '超高', max: '极限', ultra: 'Ultra' };
  const effortCache = new Map(); let effortCap = null, effortKey = '', effortSignature = '';
  const chatEffortKey = chat => chat ? chat.provider + '\n' + chat.model : '';
  async function refreshEffort() {
    const chat = state.chat, key = chatEffortKey(chat);
    if (isCodex() || !chat?.provider || !chat?.model || !state.token || teamSelection(chat)) { effortCap = null; effortKey = ''; renderEffort(); return; }
    if (key === effortKey && effortCap) { renderEffort(); return; }
    effortKey = key;
    if (effortCache.has(key)) { effortCap = effortCache.get(key); renderEffort(); return; }
    effortCap = null; renderEffort();
    try { const cap = await api('api/effort?' + new URLSearchParams({ provider: chat.provider, model: chat.model })); effortCache.set(key, cap); if (effortKey === key) { effortCap = cap; renderEffort(); } }
    catch { if (effortKey === key) { effortKey = ''; renderEffort(); } }
  }
  function currentEffort() {
    if (!effortCap || effortCap.mode !== 'level') return '';
    const value = state.chat?.effort || '';
    return effortCap.options.some(o => o.value === value) ? value : '';
  }
  // 只有当前模型的档位已加载时才随消息提交；否则不带字段，由电脑沿用会话设置。
  function effortField(chat) { return effortCap && effortKey === chatEffortKey(chat) && effortCap.mode === 'level' ? { effort: currentEffort() } : {}; }
  function renderEffort() {
    const chip = $('effortChip'), select = $('effortSelect'), cap = effortCap;
    if (!cap || cap.mode === 'none' || !cap.options?.length || !state.chat || effortKey !== chatEffortKey(state.chat)) { chip.hidden = true; effortSignature = ''; return; }
    const value = cap.mode === 'variant' ? cap.current : currentEffort();
    const signature = JSON.stringify([cap.mode, cap.default_label, cap.options]);
    if (signature !== effortSignature) {
      const options = [];
      if (cap.mode === 'level') options.push(new Option('默认' + (cap.default_label ? '（' + cap.default_label + '）' : ''), ''));
      for (const item of cap.options) { const o = new Option((EFFORT_LABELS[item.value] || item.value) + (item.status === 'declared' ? ' · CLI 声明' : item.status === 'unverified' ? ' · 未实测' : item.status === 'doubtful' ? ' · 可能无效' : ''), item.value); if (item.model) o.dataset.model = item.model; options.push(o); }
      select.replaceChildren(...options); effortSignature = signature;
    }
    if (select.value !== value) select.value = value;
    $('effortText').textContent = EFFORT_LABELS[value] || value;
    chip.title = (cap.executor_label ? cap.executor_label + '：' : '') + (cap.note || '');
    chip.classList.toggle('is-set', cap.mode === 'level' && !!value);
    chip.hidden = false;
  }
  async function changeEffort() {
    const select = $('effortSelect'), cap = effortCap, chat = state.chat;
    if (!cap || !chat || state.busy || !state.connected || isCodex()) { renderEffort(); return; }
    const id = chat.id; let body;
    if (cap.mode === 'variant') {
      const model = select.selectedOptions[0]?.dataset.model;
      if (!model || model === chat.model) return;
      if (isRunning()) { notice('会话正在执行，结束后再切换模型档位。'); renderEffort(); return; }
      body = { id, provider: chat.provider, model };
    } else {
      if (syncedChat?.id === id && chatEffortKey(syncedChat) !== chatEffortKey(chat)) {
        // This draft has a different source from the latest desktop selection.
        state.chat = {...chat, effort:select.value}; saveDraftModel(true); renderChat(); return;
      }
      body = { id, effort: select.value };
    }
    state.busy = true; renderControls();
    try { const data = await api('api/chat/update', body); if (state.selected === id) {
      state.chat = body.provider ? data.chat : {...state.chat,effort:data.chat.effort || ''};
      saveDraftModel(true);
    } buzz(8); renderChat(); }
    catch (error) { notice(errorText(error)); renderEffort(); }
    finally { state.busy = false; renderControls(); }
  }
  function openChatSettings(expanded = false) {
    if (!state.chat || state.busy || isCodex()) return;
    saveDraft(); state.editId = state.selected; $('editTitle').value = state.chat.title || '新对话';
    $('archiveChat').textContent = state.chat.archived ? '恢复会话' : '归档会话'; $('archiveChat').disabled = isRunning();
    $('editHint').textContent = isRunning() ? '会话正在执行，可改标题；模型和归档需等任务结束。' : '任务由电脑上的 MW 执行。';
    $('chatDialog').showModal(); pushLayer('dialog'); mountPicker(true, expanded);
  }
  async function updateChat(event, archive = false) {
    event?.preventDefault(); if (state.busy || !state.connected || state.editId !== state.selected || !state.chat || isCodex()) return;
    const id = state.editId, running = isRunning(); if (archive && running) return;
    const oldTeam = teamSelection(state.chat), team = picker.team;
    const editRoute = picker.dirty && !archive && !running && state.chat.origin !== 'delegation';
    const routeChanged = editRoute && !team && picker.route && (picker.route.provider !== state.chat.provider || picker.route.model !== state.chat.model);
    const title = $('editTitle').value.trim();
    const fields = archive ? {archived:!state.chat.archived} : {...(title !== picker.initialTitle ? {title} : {}), ...(routeChanged ? picker.route : {})};
    state.busy = true; $('saveChat').disabled = $('archiveChat').disabled = true; renderControls();
    let chatSaved = false;
    try {
      if (Object.keys(fields).length) {
        const {chat} = await api('api/chat/update', {id,...fields});
        chatSaved = true;
        if (state.selected === id) state.chat = {...state.chat,...(routeChanged ? chat : withDraftModel(chat)),team_selection:oldTeam};
      }
      const selection = editRoute && !sameTeam(oldTeam,team) ? await saveTeamSelection(id,team) : oldTeam;
      if (state.selected === id && editRoute) state.chat = {...state.chat,team_selection:selection,...(selection ? {team_assist:false} : {})};
      if (!archive && !running && !selection && $('pickerAssistRow') && !$('pickerAssistRow').hidden &&
          wantsDirector() !== picker.initialAssist) {
        chatSaved = chatSaved || editRoute;
        const result = await setDirector(id,wantsDirector());
        if (state.selected === id) state.chat = {...state.chat,team_assist:result.team_assist};
      }
      if (state.selected === id && !running && !archive) saveDraftModel(true);
      $('chatDialog').close(); renderChat(); sync(true);
    }
    catch (error) {
      $('editHint').textContent = (chatSaved ? '会话已保存，项目组选择待核对。' : '') + errorText(error);
      if (chatSaved) { renderChat(); sync(true); }
    }
    finally { state.busy = false; $('saveChat').disabled = false; $('archiveChat').disabled = isRunning(); renderControls(); }
  }
  // 新脚本可能先于缓存里的入口页更新。操作按钮和事件绑定一起安装。
  for (const [id, anchor, label] of [['moreCodex','openFiles','更早消息'], ['openCodex','attach','在电脑打开']]) {
    const button = element('button','secondary compact-button',label);
    button.id = id; button.type = 'button'; button.hidden = true; $(anchor).before(button);
  }
  $('openCodex').title = '在电脑 Codex 打开此会话，不会重复提交消息';
  if (unified) {
    // The Android shell supplies the workspace switcher. Reuse the original
    // controls so that busy state, permissions and event handlers stay intact.
    document.documentElement.classList.add('unified');
    document.title = 'MW · Workstation';
    $('newChat').before($('connection'));
    $('listMore').hidden = $('chatMore').hidden = false;
    const menu = $('remoteActions');
    for (const [id,group,label] of [
      ['chatOptions','conversationActions','会话设置'],['openFiles','conversationActions','查看电脑文件'],
      ['sync','computerActions','同步会话'],['settings','computerActions','电脑端设置']
    ]) {
      const button = $(id);
      if (id === 'chatOptions') button.replaceChildren(icon('chat'));
      button.classList.remove('icon-button');
      button.append(document.createTextNode(label));
      $(group).append(button);
    }
    function openActions(forChat) {
      menu.chatId = state.selected;
      $('conversationActions').hidden = !forChat || !state.chat;
      const shared = document.documentElement.classList.contains('shared-menu');
      $('remoteActionsTitle').textContent = shared ? 'Workstation 工具'
        : forChat && state.chat ? $('chatTitle').textContent : '电脑端';
      pair.hidden = !shared || !!state.token;
      $('sync').hidden = !pair.hidden;
      $('remoteActionsInfo').textContent = [forChat && state.chat && $('chatMeta').textContent, $('syncTime').textContent].filter(Boolean).join(' · ');
      menu.showModal();
    }
    $('listMore').onclick = () => openActions(false);
    $('chatMore').onclick = () => openActions(true);
    // New shells supply one native overflow button. Keep the web buttons in
    // older builds and until the host has positively detected this handler.
    const updates=element('button','workspace-updates','检查更新');
    updates.type='button';updates.prepend(icon('sync'));updates.onclick=()=>showSettings('updates');
    const pair=element('button','','连接电脑');
    pair.hidden=true;pair.type='button';pair.prepend(icon('gear'));pair.onclick=()=>showSettings('connection');
    $('computerActions').append(updates,pair);
    window.mwWorkspaceMenu=(action='')=>{
      if (!['','settings','update','history','new'].includes(action)) return false;
      if (!action && menu.open) { menu.close(); return true; }
      if (state.busy || state.updateBusy || document.querySelector('dialog[open]') || !$('fileViewer').hidden ||
          (state.view === 'settings' && $('token').value)) {
        toast('请先完成当前操作'); return false;
      }
      if (action === 'new' && (!state.connected || !state.bootstrap)) {
        toast(state.token ? '请先连接电脑' : '请先配置连接口令'); return false;
      }
      if (action === 'history' && !state.token) { toast('请先连接电脑'); return false; }
      saveDraft();
      if (action === 'settings' || action === 'update') {
        showSettings(action === 'update' ? 'updates' : 'connection');
        return true;
      }
      if (state.view === 'settings') closeSettings();
      const inChat = $('workspace').classList.contains('show-chat');
      if (action === 'new') openNew();
      else if (action === 'history') {
        if (inChat && narrow()) showList();
        else $('search').focus();
      } else openActions(!!state.token && (!narrow() || inChat));
      return true;
    };
    window.mwWorkspaceMenu.shared=true;
    // Only the selected identifier and unsent composer state cross into the signed app.
    window.mwSessionSource=()=>{
      if(!state.connected || !state.chatReady || !state.chat || state.selected!==state.chat.id || state.busy || state.chat.archived ||
         $('workspace').hidden || !$('workspace').classList.contains('show-chat') ||
         isRunning() || isCodex(state.selected) || state.view==='settings' || document.querySelector('dialog[open]') ||
         !$('fileViewer').hidden || (!draftMatchesTarget() && $('prompt').value) || pendingRequest())
        return {ok:false,error:'请先同步普通电脑会话并处理正在运行或待核对的任务'};
      const files=draftFiles();
      if(files.some(x=>x.status!=='ready'))return {ok:false,error:'请先完成附件上传'};
      const text=$('prompt').value;
      const draft=text||files.length?{text,attachment_ids:files.map(x=>x.id),
        settings:{provider:state.chat.provider,model:state.chat.model,effort:state.chat.effort||''}}:null;
      return {ok:true,chat_id:state.selected,title:state.chat.title,...(draft?{draft}:{})};
    };
    // Android's mwBack closes this transient sheet directly. Do not push it
    // onto WebView history over the dialogs that its buttons open.
    menu.addEventListener('click', event => {
      if (event.target.closest('button')) menu.close();
    },true);
    document.querySelector('.welcome-lead').textContent = '首次连接请输入电脑端的独立连接口令。对话和任务在电脑上运行。';
  }
  const alternateButton = element('button','alternate-delivery'); alternateButton.id = 'alternateDelivery'; alternateButton.type = 'button'; alternateButton.hidden = true;
  $('send').before(alternateButton); alternateButton.onclick = e => send(e,true);
  const rebindButton = element('button','rebind-draft','用于当前输入'); rebindButton.id = 'rebindDraft'; rebindButton.type = 'button'; rebindButton.hidden = true;
  $('composerHint').after(rebindButton); rebindButton.onclick = () => { bindDraft(); renderControls(); };
  $('composer').addEventListener('submit', send);
  $('openCodex').addEventListener('click', async () => {
    const chatId = state.selected;
    if (!isCodex(chatId) || !codexReady() || !state.connected || state.busy || pendingRequest() ||
        state.chat.can_open !== true || !(state.chat.queue_count > 0)) return;
    state.busy = true; renderControls();
    try {
      await api('api/codex/open', {chat_id:chatId});
      if (state.selected === chatId) { codex.detail = null; toast('已请求电脑打开原会话，等待 Codex 接收'); }
      sync();
    } catch (error) { notice(errorText(error)); }
    finally { state.busy = false; renderControls(); }
  });
  $('retryPending').addEventListener('click', async () => {
    const entry = pendingRequest(); if (!entry || state.busy || !state.connected || state.run?.replaying) return;
    const [key] = entry, [path, body] = JSON.parse(key), chatId = state.selected;
    if (isCodex(chatId) ? !codexReady() || !['api/codex/queue','api/codex/open'].includes(path) || body.chat_id !== chatId : path.startsWith('api/codex/')) return;
    state.busy = true; renderControls();
    try {
      await api(path, body);
      if (isCodex(chatId) && state.selected === chatId) codex.detail = null;
      if (body.call_id && Array.isArray(body.selections)) {
        const key = answerKey(chatId,body.run_id,body.call_id);
        if (structuredQuestion()?.key === key) structuredQuestion().submitted = true;
        forgetAnswer(key);
      } else if (path !== 'api/codex/open' && body.text && state.drafts[chatId]?.trim() === body.text) clearSentDraft(chatId,state.drafts[chatId]);
      notice('已确认提交结果，正在同步。'); sync();
    } catch (error) { notice(errorText(error)); }
    finally { state.busy = false; renderControls(); }
  });
  $('dismissPending').addEventListener('click', () => {
    const entry = pendingRequest(); if (!entry || state.busy) return;
    delete state.requests[entry[0]]; storage.write('requests', state.requests);
    notice('已解除待核对状态。草稿仍保留，请按已看到的电脑记录决定下一步。'); renderControls();
  });
  $('prompt').addEventListener('input', () => { bindDraft(); saveDraft(); renderControls(); });
  let guardEnabled = false, composing = false;
  const guard = element('button'); guard.id = 'sendGuard'; guard.type = 'button';
  const shield=document.createElementNS('http://www.w3.org/2000/svg','svg');
  const outline=document.createElementNS(shield.namespaceURI,'path');
  shield.setAttribute('viewBox','0 0 24 24');shield.setAttribute('aria-hidden','true');
  shield.classList.add('icon');shield.append(outline);guard.append(shield);
  $('attach').after(guard);
  function paintGuard() {
    outline.setAttribute('d','M12 2 4 5v6c0 5 3.2 8.6 8 11 4.8-2.4 8-6 8-11V5z'+(guardEnabled?' M8.5 11.5l2.5 2.5 4.5-5':''));
    guard.setAttribute('aria-pressed',String(guardEnabled));
    guard.setAttribute('aria-label','临时发送保护');
    guard.title = guardEnabled ? '点击发送前确认，Ctrl/⌘ + Enter 直接发送' : '开启临时发送保护';
  }
  guard.onclick = () => {
    guardEnabled = !guardEnabled; paintGuard();
    toast(guardEnabled ? '点击发送会先确认，Ctrl/⌘ + Enter 直接发送。' : '已关闭发送保护');
  };
  paintGuard();
  const custom = element('textarea'); custom.id = 'questionCustom'; custom.rows = 1; custom.maxLength = 20000;
  custom.setAttribute('aria-label','自定义回答'); custom.hidden = true; $('prompt').after(custom);
  custom.oninput = () => {
    const q = structuredQuestion();
    if (!q?.allowCustom || q.submitted) return;
    q.custom = custom.value;
    if (q.custom && !q.multi) q.selected = [];
    updateAnswer(q);
  };
  for (const input of [$('prompt'),custom]) {
    input.addEventListener('compositionstart',()=> { composing = true; });
    input.addEventListener('compositionend',()=> { composing = false; });
    input.addEventListener('blur',()=> { composing = false; });
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey) && !event.shiftKey && !composing && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        if (!event.repeat) send(event, alternateDelivery() && selectedProvider().default_send_now === false);
      }
    });
  }
  $('back').addEventListener('click', () => showList());
  window.addEventListener('popstate', () => { if (skipPop) { skipPop--; afterPop.splice(0).forEach(fn => fn()); return; } closeTop(); });
  for (const dialog of document.querySelectorAll('dialog')) dialog.addEventListener('close', () => {
    if (dialog === $('remoteActions')) return;
    if (dialog === $('directorDialog')) director = null;
    if (!dialog._popped) popLayer('dialog');
    dialog._popped = false;
  });
  $('sync').addEventListener('click', () => sync(true, { visual: true }));
  $('newChat').addEventListener('click', openNew);
  $('newProject').addEventListener('change', () => {
    if (!picker || picker.edit) return;
    picker.teamRequest++; picker.teams = null;
    if (picker.team?.mode === 'history') picker.team = null;
    renderPicker(); if (!$('pickerPanel').hidden) loadPickerCatalog();
  });
  $('pickerToggle').addEventListener('click', () => togglePicker($('pickerPanel').hidden));
  $('pickerKind').addEventListener('change', () => { filterSources(); picker.limit = 80; renderPicker(); loadPickerCatalog(); });
  $('pickerSource').addEventListener('change', () => { picker.limit = 80; renderPicker(); loadPickerCatalog(); });
  for (const id of ['pickerSearch','pickerFamily']) $(id).addEventListener(id === 'pickerSearch' ? 'input' : 'change', () => { picker.limit = 80; $('pickerList').scrollTop = 0; renderPicker(); });
  $('pickerRefresh').addEventListener('click', () => loadPickerCatalog(true));
  $('pickerSearch').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.isComposing) event.preventDefault();
  });
  $('newForm').addEventListener('submit', createChat);
  $('stop').addEventListener('click', async () => {
    if (state.busy || !isRunning() || !state.connected) return;
    const runId = state.run.id; state.busy = true; renderControls();
    try { await api('api/cancel', { run_id: runId }); sync(); } catch (error) { notice(errorText(error)); }
    finally { state.busy = false; renderControls(); }
  });
  $('settings').addEventListener('click', () => showSettings()); $('connect').addEventListener('click', () => showSettings('connection'));
  $('settingsBack').addEventListener('click', () => closeSettings());
  document.querySelectorAll('[data-settings-tab]').forEach(button => button.addEventListener('click', () => showSettings(button.dataset.settingsTab)));
  document.querySelectorAll('[data-reading-size]').forEach(button => button.addEventListener('click', () => setReading({ size: button.dataset.readingSize })));
  document.querySelectorAll('[data-reading-font]').forEach(button => button.addEventListener('click', () => setReading({ font: button.dataset.readingFont })));
  $('reconnect').addEventListener('click', () => sync(true, { visual: true }));
  $('refreshProcesses').addEventListener('click', loadProcesses);
  $('refreshQuota').addEventListener('click', () => loadQuota(true));
  $('checkUpdate').addEventListener('click', checkUpdate);
  $('refreshInterface').addEventListener('click', refreshInterface);
  $('chatOptions').addEventListener('click', () => openChatSettings());
  $('moreCodex').addEventListener('click', () => { if (state.connected && codexReady() && state.chat.has_more) loadCodexChat(true); });
  $('chatMeta').addEventListener('click', () => openChatSettings(true));
  $('effortSelect').addEventListener('change', changeEffort);
  $('openFiles').addEventListener('click', openFilesDialog);
  $('attach').addEventListener('click', () => { if (APP_VERSION && !versionAtLeast(APP_VERSION, '1.2.0')) { notice('选择文件需要 APP 1.2.0：请到「设置 → 更新」安装新版。'); return; } $('fileInput').click(); });
  $('fileInput').addEventListener('change', () => { const chosen = [...$('fileInput').files]; $('fileInput').value = ''; if (chosen.length) addFiles(chosen); });
  $('notifyAllow').addEventListener('click', () => { native?.requestNotifications?.(); setTimeout(renderNotify, 1500); });
  $('notifyTest').addEventListener('click', () => { native?.testNotification?.(); toast('已发送测试通知'); });
  $('notifyAlways').addEventListener('change', () => { native?.setWatchMode?.($('notifyAlways').checked ? 'always' : 'active'); renderNotify(); });
  window.addEventListener('mw-open', event => { const id = String(event.detail || ''); if (/^[A-Za-z0-9_-]{1,100}$/.test(id) && state.token) openFromToast(id); });
  $('filesForm').addEventListener('submit', event => { event.preventDefault(); const path = $('filePath').value.trim(); if (!path) return; $('filesDialog').close(); openFile(path); });
  $('viewerBack').addEventListener('click', () => closeViewer());
  $('viewerCopy').addEventListener('click', () => { if (viewerText) copyText(viewerText); });
  $('viewerExternal').addEventListener('click', openExternal);
  $('viewerWrap').addEventListener('click', () => { const wrap = $('viewerBody').classList.toggle('nowrap'); $('viewerWrap').setAttribute('aria-pressed', String(!wrap)); });
  // 消息里的文件路径：点一下临时打开。
  $('messages').addEventListener('click', event => {
    const ref = event.target instanceof Element ? event.target.closest('.file-reference') : null;
    if (ref && !getSelection()?.toString()) { event.preventDefault(); openFile(ref.title || ref.textContent); }
  });
  let jumpFrame = 0;
  $('messages').addEventListener('scroll', () => { cancelAnimationFrame(jumpFrame); jumpFrame = requestAnimationFrame(() => { updateJump(); updateRail(); }); showRail(); }, { passive: true });
  $('chatRail').addEventListener('pointerdown', event => {
    if (event.target.closest('.rail-tick') && event.pointerType === 'mouse') return;
    railDragging = true; $('chatRail').setPointerCapture?.(event.pointerId); clearTimeout(railTimer);
    const i = railPick(event); if (i >= 0) { jumpTurn(i); showRailTip(i); buzz(5); } event.preventDefault();
  });
  $('chatRail').addEventListener('pointermove', event => {
    if (!railDragging) return; const i = railPick(event);
    if (i >= 0 && i !== railActive) { jumpTurn(i); showRailTip(i); buzz(5); }
  });
  const endRail = () => { if (!railDragging) return; railDragging = false; hideRailSoon(); };
  $('chatRail').addEventListener('pointerup', endRail); $('chatRail').addEventListener('pointercancel', endRail);
  window.addEventListener('resize', () => { if (state.chat) renderRail(); });
  $('jumpLatest').addEventListener('click', () => { const area = $('messages'); state.newContent = false; area.scrollTo({ top: area.scrollHeight, behavior: 'smooth' }); });
  // 会话列表顶部下拉同步。
  let pullStart = null, pullReady = false;
  const sessions = $('sessions'), pullHint = $('pullHint');
  sessions.addEventListener('touchstart', event => { pullStart = sessions.scrollTop <= 0 && event.touches.length === 1 && state.token ? event.touches[0].clientY : null; pullReady = false; }, { passive: true });
  // 跟手：拖动时高度不走过渡，按阻尼曲线渐进；越过阈值只轻震一次，回退再越过才再震。
  const PULL_READY = 84, PULL_MAX = 56;
  sessions.addEventListener('touchmove', event => {
    if (pullStart === null) return;
    const distance = event.touches[0].clientY - pullStart; if (distance <= 0) { pullHint.style.height = '0px'; pullHint.style.setProperty('--pull', '0'); return; }
    const ready = distance > PULL_READY; if (ready && !pullReady) buzz(8); pullReady = ready;
    pullHint.classList.add('dragging');
    pullHint.style.height = (PULL_MAX * (1 - Math.exp(-distance / 110))).toFixed(1) + 'px';
    pullHint.style.setProperty('--pull', Math.min(distance / PULL_READY, 1).toFixed(3));
    const label = pullReady ? '松开同步' : '下拉同步'; if (pullHint.textContent !== label) pullHint.textContent = label; pullHint.classList.toggle('ready', pullReady);
  }, { passive: true });
  const endPull = () => { if (pullStart !== null && pullReady) sync(true, { visual: true }); pullStart = null; pullReady = false; pullHint.classList.remove('dragging', 'ready'); pullHint.style.height = '0px'; pullHint.style.setProperty('--pull', '0'); };
  sessions.addEventListener('touchend', endPull); sessions.addEventListener('touchcancel', endPull);
  $('chatForm').addEventListener('submit', updateChat);
  $('archiveChat').addEventListener('click', event => updateChat(event, true));
  document.querySelectorAll('[data-close]').forEach(button => button.addEventListener('click', () => $(button.dataset.close).close()));
  $('settingsForm').addEventListener('submit', event => {
    event.preventDefault(); if (state.busy) { notice('请等待当前提交结束。'); return; }
    const token = $('token').value.trim(); if (!token) return;
    if (token !== state.token) resetConnection(token);
    $('token').value = ''; notice(); sync(true, { visual: true });
  });
  $('logout').addEventListener('click', () => { if (state.busy || state.quotaBusy) return; resetConnection(''); $('token').value = ''; closeSettings(); notice('已清除此设备的口令、消息缓存和草稿。'); });
  $('projectFilter').addEventListener('change', () => { const value = $('projectFilter').value; if (value === AUX_PICK) { $('projectFilter').value = state.project; pickAuxiliary(); return; } chooseProject(value); });
  $('archiveFilter').addEventListener('change', () => { state.archived = $('archiveFilter').value === 'true'; state.limit = 40; state.generation++; sync(); });
  let searchTimer;
  $('search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { state.query = $('search').value.trim(); state.limit = 40; state.generation++; sync(); }, 250); });
  $('moreChats').addEventListener('click', () => { state.limit += 40; state.generation++; sync(); });
  function resume() {
    if (!visible()) return;
    const waking = suspended;
    suspended = false;
    if (!waking && state.syncing) return;
    sync(true);
    if (state.view === 'settings' && state.settingsTab === 'processes') loadProcesses();
    if (state.view === 'settings' && state.settingsTab === 'quota') loadQuota(false);
  }
  function pauseSync() {
    suspended = true;
    saveDraft();
    clearTimeout(state.timer); state.again = false;
    clearInterval(state.quotaPoll); state.quotaPoll = null;
    // Only read requests are abortable. In-flight sends and uploads retain
    // their original request IDs and can finish without being submitted again.
    for (const controller of state.controllers) controller.abort();
  }
  document.addEventListener('visibilitychange', () => { if (visible()) resume(); else pauseSync(); });
  window.addEventListener('pageshow', e => { if (e.persisted || suspended) resume(); });
  window.addEventListener('online', () => { offline = false; retryDelay = 0; resume(); });
  window.addEventListener('mw-resume', () => { state.paused = false; resume(); });
  window.addEventListener('mw-pause', () => { state.paused = true; pauseSync(); });
  window.addEventListener('offline', () => {
    offline = true;
    clearTimeout(state.timer); clearInterval(state.quotaPoll); state.quotaPoll = null;
    if (state.token) { markDisconnected({offline:true}); renderControls(); }
  });
  window.addEventListener('pagehide', pauseSync);
  const fragmentToken = new URLSearchParams(location.hash.slice(1)).get('token');
  if (fragmentToken) { history.replaceState(null, '', location.pathname + location.search); if (fragmentToken !== state.token) resetConnection(fragmentToken); }
  if (state.token && state.cached) {
    state.bootstrap = state.cached.bootstrap; state.chats = state.cached.chats || []; state.lastSync = state.cached.time || 0;
    state.project = state.cached.project || ''; state.query = state.cached.query || ''; state.archived = !!state.cached.archived; $('search').value = state.query; $('archiveFilter').value = String(state.archived);
    state.chat = isCodex() ? {id:state.selected, title:'桌面 Codex', messages:[]} : state.cached.chatData?.[state.selected] || null; $('prompt').value = state.drafts[state.selected] || '';
    state.chat = withDraftModel(state.chat);
    if (state.chat) $('workspace').classList.add('show-chat');
  }
  try { history.replaceState({ mwLayer: 'base' }, ''); } catch {}
  if ($('workspace').classList.contains('show-chat') && narrow()) pushLayer('chat');
  renderProjects(); renderList(); renderChat(); renderControls();
  const resumeView = storage.read('resumeView', null); if (resumeView) { try { localStorage.removeItem(PREFIX + 'resumeView'); } catch {} if (resumeView.view === 'settings') { showSettings(resumeView.tab || 'updates'); state.messageScroll = finite(resumeView.scroll) || 0; } }
  if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register(new URL('sw.js', BASE)).catch(() => {});
  // A raw ticket in a message must not bypass the legacy-shell preview sandbox.
  document.addEventListener('click', event => {
    if (!restrictedHtml()) return;
    const link = event.target instanceof Element ? event.target.closest('a[href]') : null;
    if (!link) return;
    try {
      const url = new URL(link.href, BASE);
      // Decode routing bytes without rejecting valid filenames such as "100%.html".
      const decoded = url.pathname.replace(/%([0-9a-f]{2})/gi, (_, hex) => String.fromCharCode(parseInt(hex, 16)));
      const path = new URL(decoded, url.origin).pathname;
      if (url.origin === BASE.origin && path.startsWith(BASE.pathname + 'api/file/view/')) {
        event.preventDefault(); event.stopImmediatePropagation(); toast('请先在「设置 → 更新」安装新版 APP，再打开文件链接。');
      }
    } catch {}
  }, true);
  window.addEventListener('mw-native-ready', () => {
    native = window.MWNative || null;
    try { native?.setToken?.(state.token || ''); } catch {}
    // During startup the page may not yet have received an authoritative
    // active list. Do not wipe pending native reminders with a synthetic [].
    if (visible() && state.knownActive !== null) announceRuns();
    renderNotify();
    if (viewerData && !$('fileViewer').hidden) showView($('viewerTabs').querySelector('[aria-selected="true"]')?.dataset.view || 'preview');
  });
  native?.setToken?.(state.token || '');
  renderDraftFiles();
  if (state.token) sync(true);
})();
