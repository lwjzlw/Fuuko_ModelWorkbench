// Private stdin transport for the native headless runner. Its original run,
// history, sandbox, tools and turn completion remain owned by DSH.
import {randomUUID} from 'node:crypto';
import {createRequire} from 'node:module';
import {createInterface} from 'node:readline';
import {pathToFileURL} from 'node:url';

export const name = 'mw-headless-input';

export async function apply(ctx) {
  const entry = createRequire(process.argv[1]).resolve('@deepseek-ai/dsh-llm');
  const {createUserMessage} = await import(pathToFileURL(entry).href);
  const lines = createInterface({input: process.stdin, crlfDelay: Infinity});
  const publish = event => process.stdout.write(JSON.stringify(event) + '\n');
  const admitted = new Map();
  const descendants = new Set();
  let root, started = false, closed = false, waiting, sequence = Promise.resolve();

  ctx.on('agent/created', ({agent}) => { root ??= agent; });
  ctx.on('session/created', session => {
    const parent = session.header.parentSession;
    if (root && (parent === root.session.id || descendants.has(parent))) descendants.add(session.id);
  });
  ctx.on('session/event', (session, event) => {
    if (!descendants.has(session.id)) return; // Root calls already arrive via DSH's JSON projector.
    const agentId = session.id, record = event.data;
    if (event.type === 'tool/call') {
      const args = record.arguments || '{}';
      let input = args.slice(0, 8192);
      if (args.length <= 8192) { try { input = JSON.parse(args); } catch {} }
      publish({type:'tool_call', agentId, callId:agentId + ':' + record.callId, tool:record.name, input,
        truncated:args.length > 8192});
    } else if (event.type === 'tool/result' && event.surfaceOp === 'append') {
      const m = record.message;
      const text = m.content.filter(b => b.type === 'text').map(b => b.text).join('');
      publish({type:'tool_result', agentId, callId:agentId + ':' + m.toolCallId, status:m.isError ? 'error' : 'completed',
        result:text.slice(0, 8192), truncated:text.length > 8192});
    }
  });
  ctx.on('agent/inbox/claimed', ({agent, message}) => {
    if (agent !== root || !admitted.has(message.id)) return;
    publish({type: 'mw_ack', id: admitted.get(message.id)});
    admitted.delete(message.id);
  });

  // MW presents one decision at a time even if several native tools ask in parallel.
  function ask(signal, prompt) {
    const work = sequence.then(() => new Promise((resolve, reject) => {
      if (signal?.aborted || closed) return reject(new Error('DSH request cancelled'));
      const id = 'dsh-ask-' + randomUUID();
      const finish = reply => {
        signal?.removeEventListener('abort', abort);
        waiting = undefined;
        publish({type: 'mw_decided', id, answered: !!reply, text: reply?.text, inputId: reply?.id});
        if (!reply) reject(new Error('DSH request cancelled'));
        else resolve(reply);
      };
      const abort = () => finish(undefined);
      waiting = {id, finish};
      signal?.addEventListener('abort', abort, {once: true});
      publish({type: 'mw_ask', id, ...prompt});
    }));
    sequence = work.catch(() => {});
    return work;
  }

  ctx.on('approval/request', async (request, next) => {
    if (!root || request.agent !== root) return next();
    const question = ['DSH 请求授权：' + request.toolName, request.displayReason?.zh || request.reason].filter(Boolean).join('\n');
    try {
      const answer = await ask(request.signal, {question, options: ['仅允许本次', '拒绝'], permission: true, parent: request.callId});
      return answer.text === '仅允许本次' ? 'allowed-once' : 'rejected';
    } catch { return 'cancelled'; }
  });
  ctx.on('user-questions/request', async (request, next) => {
    if (!root || request.agent !== root || request.wait?.timed) return next();
    const answers = [];
    for (const item of request.questions) {
      const labels = (item.options || []).map(option => option.label);
      const question = [item.header, item.question, item.detail].filter(Boolean).join('\n');
      const reply = await ask(request.signal, {question, options: labels, rows: item.options,
        multiSelect: item.multiSelect === true, parent: request.wait?.callId});
      // Preserve option boundaries, commas and multiline custom replies.
      // Older workbench inboxes sent only one text string.
      if (Array.isArray(reply.selections)) {
        const selected = [...new Set(reply.selections.filter(v => labels.includes(v)))];
        answers.push({id: item.id, selected, ...(reply.custom ? {custom: reply.custom} : {})});
        continue;
      }
      const values = item.multiSelect ? reply.text.split(/\r?\n/).map(s => s.trim()).filter(Boolean) : [reply.text];
      const selected = [...new Set(values.filter(v => labels.includes(v)))];
      const custom = values.filter(v => !labels.includes(v)).join('\n');
      answers.push({id: item.id, selected, ...(custom ? {custom} : {})});
    }
    return {answers};
  });
  lines.on('close', () => { closed = true; waiting?.finish(undefined); });
  ctx.on('dispose', () => lines.close());
  lines.on('line', line => {
    const item = JSON.parse(line);
    if (!started) {
      if (item.kind !== 'start' || typeof item.prompt !== 'string' || !item.prompt.trim()) throw new Error('Missing MW task');
      started = true;
      ctx.provide('headlessStartup', {task: item.prompt, sessionId: item.sessionId || undefined, json: true});
      return;
    }
    if (item.kind === 'answer') {
      if (waiting && item.question_id === waiting.id && typeof item.text === 'string') waiting.finish(item);
      return;
    }
    if (!root || root.status !== 'running') return;
    if (item.kind === 'flush') {
      const queued = root.inbox.nextTurn.find(m => admitted.get(m.id) === item.input_id);
      if (queued) { root.inbox.remove(queued.id); root.steer(queued); }
      return;
    }
    if (item.kind !== 'note' || typeof item.text !== 'string' || !item.text.trim()) return;
    const message = createUserMessage({content: [{type:'text', text:item.text}], source:{kind:'user'}});
    admitted.set(message.id, item.id);
    if (item.send_now) root.steer(message);
    else root.followup(message);
  });
}
