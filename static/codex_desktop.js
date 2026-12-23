"use strict";
// Native Codex conversations never become MW chats. In particular, the active MW
// project, composer, attachments, file opener and model choice must stay untouched.
(() => {
  const dialog = $('codexDesktopDialog'), open = $('openCodexDesktop');
  if (!dialog || !open) return;
  const list = $('cdList'), search = $('cdSearch'), project = $('cdProject');
  const timeline = $('cdTimeline'), messages = $('cdMessages'), input = $('cdText');
  const drafts = new Map();
  let selected = '', ready = false, next = null, limit = 12, lastMessages = '';
  let listVersion = 0, detailVersion = 0, debounce, poll;

  function date(value) {
    if (!value || !Number.isFinite(Date.parse(value))) return '';
    return new Date(value).toLocaleString('zh-CN', {month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'});
  }
  function draft(id) {
    if (!drafts.has(id)) {
      let saved;
      try { saved = JSON.parse(sessionStorage.getItem('mw-codex:' + id)); } catch {}
      const text = typeof saved?.text === 'string' ? saved.text : '';
      const pending = text && /^[a-f0-9]{32}$/.test(saved?.pending || '') ? saved.pending : '';
      drafts.set(id, {text, pending, busy:false, feedback:''});
    }
    return drafts.get(id);
  }
  function save(id) {
    const {text, pending} = draft(id), key = 'mw-codex:' + id;
    try {
      if (text || pending) sessionStorage.setItem(key, JSON.stringify({text, pending}));
      else sessionStorage.removeItem(key);
    } catch {} // In-memory drafts still work when session storage is unavailable.
  }
  function controls() {
    if (!selected) return;
    const {text, pending, busy, feedback} = draft(selected);
    input.disabled = !ready && !text;
    input.readOnly = !!pending;
    $('cdQueue').disabled = !ready || busy || !text.trim() || text.length > 64000;
    $('cdQueue').textContent = busy ? '处理中…' : pending ? '核对结果' : '排队发送';
    $('cdRelease').hidden = !pending || busy;
    $('cdReceipt').textContent = busy ? '等待本机 Codex 回执…' :
      pending ? feedback || '结果待核对，请先查看原会话。' :
      feedback || '由 Codex 按顺序处理。若一直排队，请在桌面端打开原会话。';
  }
  function markSelected() {
    for (const b of list.children) b.setAttribute('aria-current', String(b.dataset.id === selected));
  }
  async function loadList(offset = 0) {
    const version = ++listVersion;
    const params = new URLSearchParams({limit:30, offset});
    if (search.value.trim()) params.set('q', search.value.trim());
    if (project.value) params.set('project_id', project.value);
    $('cdNext').disabled = true;
    $('cdListStatus').textContent = '正在读取…';
    try {
      const data = await api('/api/codex/threads?' + params);
      if (version !== listVersion || !dialog.open) return;
      if (!offset) list.replaceChildren();
      const ids = new Set(Array.from(list.children, b => b.dataset.id));
      for (const row of data.chats) {
        if (!row.native_codex || !row.id?.startsWith('codex:') || ids.has(row.id)) continue;
        const b = button('', null, () => select(row), 'cd-row');
        b.dataset.id = row.id;
        b.title = row.title || '未命名会话';
        b.append(el('span', '', b.title), el('small', '', [row.project_name, date(row.updated_at)].filter(Boolean).join(' · ')));
        list.append(b);
        ids.add(row.id);
      }
      markSelected();
      next = data.next_offset;
      $('cdNext').hidden = !Number.isInteger(next) || next <= offset;
      $('cdListStatus').textContent = ids.size ? '' : '没有找到会话';
    } catch (error) {
      if (version === listVersion) $('cdListStatus').textContent = error.message;
    } finally {
      if (version === listVersion) $('cdNext').disabled = false;
    }
  }
  function filter() {
    clearTimeout(debounce);
    // Don't leave a send target from a different project beside the new search results.
    resetDetail();
    ++listVersion;
    list.replaceChildren();
    $('cdNext').hidden = true;
    debounce = setTimeout(loadList, 240);
  }
  function select(row) {
    if (row.id === selected) return;
    selected = row.id;
    limit = 12;
    ready = false;
    lastMessages = '';
    $('cdEmpty').hidden = true;
    $('cdThread').hidden = false;
    $('cdTitle').textContent = row.title || '未命名会话';
    $('cdMetadata').textContent = '正在读取…';
    $('cdReadError').hidden = $('cdOlder').hidden = $('cdOpen').hidden = true;
    messages.replaceChildren();
    input.value = draft(selected).text;
    markSelected();
    controls();
    loadDetail();
  }
  function resetDetail() {
    clearTimeout(poll);
    ++detailVersion;
    selected = '';
    $('cdThread').hidden = true;
    $('cdEmpty').hidden = false;
    messages.replaceChildren();
    input.value = '';
    markSelected();
  }
  function messageNode(item) {
    const user = item.role === 'user', queued = item.status === 'queued';
    const row = el('article', user ? 'cd-user' : 'cd-assistant');
    const label = queued ? '你 · 已排队' : user ? '你' : item.phase === 'commentary' ? 'Codex · 进度' : 'Codex';
    row.append(el('small', '', [label, date(item.created_at)].filter(Boolean).join('　')));
    const content = el('div', 'message-content');
    if (user) content.textContent = item.content;
    else {
      renderMarkdown(content, item.content);
      // renderMarkdown is MW's safe renderer but local links would use the *MW* project.
      for (const ref of content.querySelectorAll('.file-reference')) ref.replaceWith(el('code', '', ref.dataset.path));
      for (const node of content.querySelectorAll('.svg-actions')) node.remove();
    }
    row.append(content);
    return row;
  }
  function renderThread(chat, older) {
    const first = !lastMessages, bottom = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight;
    const selection = window.getSelection();
    const reading = !selection?.isCollapsed && messages.contains(selection?.anchorNode);
    const key = JSON.stringify(chat.messages);
    if (key !== lastMessages && (!reading || older)) {
      const rows = chat.messages.filter(m => ['user','assistant'].includes(m.role)).map(messageNode);
      messages.replaceChildren(...rows);
      if (!rows.length) messages.append(el('small', '', '暂时没有已保存的对话消息'));
      lastMessages = key;
      if (first || (!older && bottom < 60)) timeline.scrollTop = timeline.scrollHeight;
      else if (older) timeline.scrollTop = timeline.scrollHeight - timeline.clientHeight - bottom;
    }
    $('cdOlder').hidden = !chat.has_more || limit >= 100;
    $('cdTitle').textContent = chat.title || '未命名会话';
    $('cdMetadata').textContent = [chat.project_name, chat.model, chat.queue_count ? chat.queue_count + ' 条排队中' : '',
      chat.has_more && limit >= 100 ? '更早历史请在 Codex 查看' : ''].filter(Boolean).join(' · ');
    $('cdOpen').hidden = chat.can_open !== true;
    const box = draft(selected);
    if (box.clientId && chat.messages.some(m => m.role === 'user' && m.client_id === box.clientId && m.status === 'complete')) {
      box.feedback = '消息已进入原会话。';
      box.clientId = '';
    }
  }
  async function loadDetail(older = false) {
    clearTimeout(poll);
    if (!selected || !dialog.open || document.hidden) return;
    const version = ++detailVersion, id = selected, requested = older ? Math.min(100, limit + 20) : limit;
    $('cdOlder').disabled = true;
    try {
      const {chat} = await api('/api/codex/thread?' + new URLSearchParams({id, limit:requested}));
      if (version !== detailVersion || !dialog.open) return;
      if (chat?.id !== id || !chat.native_codex) throw new Error('会话已变化，请刷新。');
      limit = requested;
      renderThread(chat, older);
      ready = true;
      $('cdReadError').hidden = true;
    } catch (error) {
      if (version !== detailVersion || !dialog.open) return;
      ready = false;
      $('cdOpen').hidden = true;
      if ([401,403,404].includes(error.status)) {
        messages.replaceChildren();
        lastMessages = '';
        $('cdOlder').hidden = true;
      }
      if (!lastMessages) $('cdMetadata').textContent = '';
      $('cdReadError').textContent = '同步失败，' + error.message;
      $('cdReadError').hidden = false;
    } finally {
      if (version === detailVersion && dialog.open) {
        $('cdOlder').disabled = false;
        controls();
        poll = setTimeout(loadDetail, 5000);
      }
    }
  }
  function accepted(id, clientId) {
    const box = draft(id);
    box.clientId = clientId;
    box.text = box.pending = '';
    box.feedback = '已提交到原会话。若一直排队，请在 Codex 桌面端打开该会话。';
    if (id === selected) input.value = '';
    save(id);
  }
  async function send(event) {
    event.preventDefault();
    if (!selected || !ready || $('cdQueue').disabled) return;
    const id = selected, box = draft(id);
    if (box.busy || input.value !== box.text || !box.text.trim()) return;
    const check = !!box.pending;
    box.pending ||= Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
    box.busy = true;
    save(id);
    controls();
    try {
      const data = await api('/api/codex/queue', {chat_id:id, text:box.text, request_id:box.pending,
        ...(check ? {check_only:true} : {})});
      if (!data.queued) throw new Error('尚未收到提交回执。');
      accepted(id, data.client_id);
    } catch (error) {
      if (error.status === 400 && !check) {
        box.pending = '';
        box.feedback = error.message;
        save(id);
      } else box.feedback = (error.status ? error.message : '未收到提交回执。') + ' 请先核对原会话。';
    } finally {
      box.busy = false;
      if (id === selected) { controls(); loadDetail(); }
    }
  }
  function refresh() {
    clearTimeout(debounce);
    loadList();
    loadDetail();
  }
  open.addEventListener('click', () => {
    if (dialog.open || open.hidden) return;
    const prior = project.value;
    const projects = state.projects.filter(p => p.kind !== 'auxiliary');
    project.replaceChildren(new Option('全部项目', ''), ...projects.map(p => new Option(p.name, p.id)));
    project.value = projects.some(p => p.id === prior) ? prior : '';
    dialog.showModal();
    refresh();
  });
  dialog.addEventListener('close', () => {
    clearTimeout(debounce);
    ++listVersion;
    list.replaceChildren();
    $('cdNext').hidden = true;
    resetDetail();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(poll);
    else if (dialog.open) refresh();
  });
  $('cdRefresh').addEventListener('click', refresh);
  $('cdOpen').addEventListener('click', async () => {
    const id = selected, b = $('cdOpen');
    if (!id || !ready || b.disabled || b.hidden) return;
    b.disabled = true;
    try {
      await api('/api/codex/open', {chat_id:id});
      if (id === selected) loadDetail();
    } catch (error) {
      if (id === selected) {
        $('cdReadError').textContent = error.message;
        $('cdReadError').hidden = false;
      }
    } finally { b.disabled = false; }
  });
  $('cdBack').addEventListener('click', resetDetail);
  $('cdNext').addEventListener('click', () => loadList(next));
  $('cdOlder').addEventListener('click', () => loadDetail(true));
  search.addEventListener('input', filter);
  project.addEventListener('change', filter);
  input.addEventListener('input', () => {
    if (!selected || draft(selected).pending) return;
    draft(selected).text = input.value;
    draft(selected).feedback = draft(selected).clientId = '';
    save(selected);
    controls();
  });
  input.addEventListener('keydown', e => {
    if (e.key !== 'Enter' || e.isComposing || e.keyCode === 229 || e.shiftKey) return;
    e.preventDefault();
    if (!e.repeat && !input.readOnly) $('cdQueue').click();
  });
  $('cdComposer').addEventListener('submit', send);
  $('cdRelease').addEventListener('click', () => {
    if (!selected || draft(selected).busy || !draft(selected).pending) return;
    if (!confirm('已在原会话核对提交结果？解锁会保留草稿，再次发送将作为新消息提交。')) return;
    const box = draft(selected);
    box.pending = '';
    box.feedback = '草稿已保留，请勿重复发送已收到的内容。';
    save(selected);
    controls();
  });
})();
