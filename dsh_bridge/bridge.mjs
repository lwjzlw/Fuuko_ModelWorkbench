// DSH pure-tool companion bridge (newline-delimited JSON over stdio).
//
// Baseline: deepseek-harness f3803c96974ad4a94195fb97e5c637e9c2a3afe3.
// Supported host surface (and nothing else):
//   module exports: name, inject, apply(ctx, config) (function or default-object form)
//   inject ⊆ SUPPORTED_SERVICES = ['tools']
//   ctx.tools.register(defineTool(...)), ctx.effect(fn)
//   exec: { callId, name, arguments (frozen), token, signal }   (no agent, no parent)
// Anything else is reported as a structured error, never emulated.
//
// Requests:  {"id":n,"op":"load","path":..., "config":{...}}
//            {"id":n,"op":"describe"}
//            {"id":n,"op":"call","name":..., "arguments":{...}, "timeout_ms":n}
//            {"id":n,"op":"cancel","target":callRequestId}
//            {"id":n,"op":"shutdown"}
// Responses: {"id":n,"ok":true,"result":...} | {"id":n,"ok":false,"error":{"code","message"}}
import { register } from 'node:module'
import { createInterface } from 'node:readline'
import { pathToFileURL } from 'node:url'
import { randomUUID } from 'node:crypto'
import { callScope, installNetwork } from './net.mjs'

register(new URL('./loader-hooks.mjs', import.meta.url).href)
const NET_MODE = installNetwork()

export const SUPPORTED_SERVICES = ['tools']
export const PROTOCOL = 'mw-dsh-tool-bridge/1'
const MAX_OUTPUT_BYTES = Number(process.env.MW_DSH_MAX_OUTPUT_BYTES || 65536)
const DEFAULT_TIMEOUT_MS = Number(process.env.MW_DSH_DEFAULT_TIMEOUT_MS || 30000)
const MAX_TIMEOUT_MS = 600000
const STOP_GRACE_MS = Number(process.env.MW_DSH_STOP_GRACE_MS || 500)
const MAX_LINE_BYTES = 1024 * 1024
let poisoned = null

const tools = new Map()
const effects = []
const warnings = []
const inflight = new Map() // request id -> AbortController
let loaded = null

function send(obj) { process.stdout.write(JSON.stringify(obj) + '\n') }
function fail(id, code, message) { send({ id, ok: false, error: { code, message: String(message).slice(0, 2000) } }) }

class HostApiError extends Error { constructor(m) { super(m); this.code = 'unsupported_host_api' } }

function makeContext(pluginName) {
  const toolsApi = Object.freeze({
    register(tool) {
      if (!tool || tool.__bridgeTool !== true) throw new HostApiError('ctx.tools.register accepts only defineTool() results')
      if (tools.has(tool.name)) throw new HostApiError(`duplicate tool ${tool.name}`)
      tools.set(tool.name, tool)
      return () => tools.delete(tool.name)
    },
  })
  const base = {
    tools: toolsApi,
    name: pluginName,
    // Diagnostics only: messages are returned in the load result (`warnings`), never hidden.
    logger: Object.freeze(Object.fromEntries(['debug', 'info', 'warn', 'error'].map(level => [level, (...a) => {
      if (warnings.length < 50) warnings.push({ level, message: a.map(String).join(' ').slice(0, 500) })
    }]))),
    effect(fn) {
      if (typeof fn !== 'function') throw new HostApiError('ctx.effect expects a function')
      const disposer = fn()
      if (typeof disposer === 'function') effects.push(disposer)
      return () => {}
    },
  }
  return new Proxy(base, {
    get(target, prop) {
      if (typeof prop === 'symbol' || prop === 'then') return undefined
      if (Object.hasOwn(target, prop)) return target[prop]
      throw new HostApiError(`ctx.${String(prop)} is not provided by the bridge (supported: tools, effect)`)
    },
  })
}

function pickPlugin(mod) {
  if (typeof mod.apply === 'function') return { name: mod.name, inject: mod.inject, apply: mod.apply }
  const d = mod.default
  if (d && typeof d === 'object' && typeof d.apply === 'function') return { name: d.name, inject: d.inject, apply: d.apply.bind(d) }
  if (typeof d === 'function') return { error: 'class-form or default-function plugins are not supported' }
  return { error: 'module exports no apply(ctx)' }
}

function normalizeInject(inject) {
  if (inject === undefined) return []
  if (Array.isArray(inject)) return inject.map(String)
  if (inject && typeof inject === 'object') {
    // Object form { required: [...], optional: [...] } or { name: {required} }
    if (Array.isArray(inject.required) || Array.isArray(inject.optional)) return [...(inject.required ?? []), ...(inject.optional ?? [])].map(String)
    return Object.keys(inject)
  }
  return null
}

async function load(id, req) {
  if (loaded) return fail(id, 'already_loaded', `plugin ${loaded.name} is already loaded`)
  let mod
  try {
    mod = await import(pathToFileURL(String(req.path)).href)
  } catch (e) {
    const unsupported = e && (e.code === 'ERR_DSH_UNSUPPORTED_DEPENDENCY' || /unsupported_dependency/.test(String(e.message)))
    return fail(id, unsupported ? 'unsupported_dependency' : 'load_failed', e && e.message)
  }
  const plugin = pickPlugin(mod)
  if (plugin.error) return fail(id, 'unsupported_plugin_form', plugin.error)
  const inject = normalizeInject(plugin.inject)
  if (inject === null) return fail(id, 'unsupported_plugin_form', 'inject has an unrecognised shape')
  const missing = inject.filter(s => !SUPPORTED_SERVICES.includes(s))
  if (missing.length) return fail(id, 'unsupported_service', `requires services not provided by the bridge: ${missing.join(', ')}`)
  const name = String(plugin.name ?? 'anonymous')
  try {
    await plugin.apply(makeContext(name), req.config ?? {})
  } catch (e) {
    tools.clear()
    await runEffects()
    return fail(id, e && e.code === 'unsupported_host_api' ? 'unsupported_host_api' : (e && e.code === 'unsupported_schema' ? 'unsupported_schema' : 'apply_failed'), e && e.message)
  }
  loaded = { name, inject }
  send({ id, ok: true, result: { plugin: name, inject, tools: [...tools.keys()], protocol: PROTOCOL, net_mode: NET_MODE, warnings: [...warnings] } })
}

function describe(id) {
  if (!loaded) return fail(id, 'not_loaded', 'no plugin loaded')
  send({ id, ok: true, result: {
    protocol: PROTOCOL,
    plugin: loaded.name,
    supported_services: SUPPORTED_SERVICES,
    max_output_bytes: MAX_OUTPUT_BYTES,
    tools: [...tools.values()].map(t => ({ name: t.name, description: t.description, inputSchema: t.inputSchema })),
  } })
}

function deepFreeze(v) {
  if (v && typeof v === 'object') { Object.values(v).forEach(deepFreeze); Object.freeze(v) }
  return v
}

async function call(id, req) {
  if (!loaded) return fail(id, 'not_loaded', 'no plugin loaded')
  const tool = tools.get(req.name)
  if (!tool) return fail(id, 'unknown_tool', `no tool named ${req.name}`)
  let args
  try {
    args = deepFreeze(JSON.parse(JSON.stringify(req.arguments ?? {})))
    tool.validateArgs(args)
  } catch (e) {
    return fail(id, e.code === 'invalid_arguments' ? 'invalid_arguments' : 'invalid_arguments', e.message)
  }
  if (poisoned) return fail(id, 'bridge_poisoned', poisoned)
  const timeout = Math.min(Math.max(1, Number(req.timeout_ms) || DEFAULT_TIMEOUT_MS), MAX_TIMEOUT_MS)
  const controller = new AbortController()
  inflight.set(id, controller)
  // Stop semantics: after abort (cancel/timeout) we wait up to STOP_GRACE_MS
  // for execute() to actually settle. Only then is "cancelled"/"timeout"
  // reported with stopped:true. If it does not settle, the call is reported as
  // stop_unconfirmed, the bridge is poisoned (no further calls) and the host
  // must terminate the whole process tree. We never claim a stop we did not see.
  let replied = false
  let stopReason = null // 'cancelled' | 'timeout'
  let graceTimer = null
  const reply = (fn) => { if (replied) return; replied = true; clearTimeout(timer); clearTimeout(graceTimer); inflight.delete(id); fn() }
  const beginStop = (reason) => {
    if (stopReason || replied) return
    stopReason = reason
    graceTimer = setTimeout(() => {
      poisoned = `call ${id} (${tool.name}) ignored ${reason}; work may still be running`
      reply(() => fail(id, 'stop_unconfirmed', `${reason} requested but ${tool.name} did not settle within ${STOP_GRACE_MS} ms; bridge poisoned, host must terminate the process tree`))
    }, STOP_GRACE_MS)
  }
  const timer = setTimeout(() => {
    controller.abort(Object.assign(new Error('timeout'), { name: 'TimeoutError' }))
    beginStop('timeout')
  }, timeout)
  controller.signal.addEventListener('abort', () => beginStop(controller.signal.reason?.name === 'TimeoutError' ? 'timeout' : 'cancelled'))
  const exec = Object.freeze({
    callId: `bridge-${id}`, name: tool.name, arguments: args, token: randomUUID(), signal: controller.signal,
  })
  const settledAfterStop = () => reply(() => send({ id, ok: false, error: {
    code: stopReason, message: stopReason === 'timeout' ? `tool ${tool.name} exceeded ${timeout} ms` : 'call cancelled',
    // execute() settling does NOT prove that processes or timers it started have stopped.
    settled: true, stopped: false } }))
  const network = []
  try {
    const value = await callScope.run(network, () => tool.execute(args, exec))
    if (stopReason) return settledAfterStop()
    const snapshot = JSON.parse(JSON.stringify(value === undefined ? null : value))
    tool.validateOutput(snapshot)
    let content = null
    if (tool.render) content = tool.render(args, snapshot)
    // network: every fetch this call made (url, mode, outcome). A plugin that turns a
    // failed fetch into a friendly error string is still reported as such here.
    const payload = { value: snapshot, content, network: { mode: NET_MODE, requests: network } }
    const size = Buffer.byteLength(JSON.stringify(payload), 'utf8')
    if (size > MAX_OUTPUT_BYTES) return reply(() => fail(id, 'output_too_large', `result is ${size} bytes; limit ${MAX_OUTPUT_BYTES}`))
    reply(() => send({ id, ok: true, result: payload }))
  } catch (e) {
    if (stopReason) return settledAfterStop()
    const code = e && e.code === 'invalid_output' ? 'invalid_output' : (e && e.code === 'unsupported_host_api' ? 'unsupported_host_api' : 'tool_error')
    reply(() => fail(id, code, e && e.message))
  }
}

async function runEffects() {
  while (effects.length) { try { await effects.pop()() } catch { /* best effort */ } }
}

async function shutdown(id) {
  for (const c of inflight.values()) c.abort(new Error('shutdown'))
  tools.clear()
  await runEffects()
  if (id !== undefined) send({ id, ok: true, result: { shutdown: true } })
  process.exit(0)
}

const rl = createInterface({ input: process.stdin })
rl.on('line', (line) => {
  if (Buffer.byteLength(line, 'utf8') > MAX_LINE_BYTES) return fail(null, 'bad_request', 'request line too large')
  let req
  try { req = JSON.parse(line) } catch { return fail(null, 'bad_request', 'invalid JSON line') }
  const id = req.id ?? null
  switch (req.op) {
    case 'load': return void load(id, req)
    case 'describe': return describe(id)
    case 'status': return send({ id, ok: true, result: { poisoned, inflight: [...inflight.keys()] } })
    case 'call': return void call(id, req)
    case 'cancel': {
      const c = inflight.get(req.target)
      if (!c) return fail(id, 'unknown_call', `no in-flight call ${req.target}`)
      c.abort(new Error('cancelled'))
      // Only the request is acknowledged here; the call's own reply says whether it stopped.
      return send({ id, ok: true, result: { cancel_requested: req.target } })
    }
    case 'shutdown': return void shutdown(id)
    default: return fail(id, 'bad_request', `unknown op ${req.op}`)
  }
})
rl.on('close', () => { void shutdown(undefined) })
process.on('uncaughtException', (e) => { fail(null, 'bridge_crash', e && e.message); process.exit(70) })
process.on('unhandledRejection', (e) => { fail(null, 'bridge_crash', e && e.message) })
send({ id: null, ok: true, result: { ready: true, protocol: PROTOCOL, node: process.version } })
