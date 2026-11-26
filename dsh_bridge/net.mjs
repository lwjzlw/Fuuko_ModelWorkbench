// Observed network layer for the DSH tool bridge.
//
// Every globalThis.fetch made while a tool call runs is attributed to that call
// (AsyncLocalStorage) and reported back in the call result as `network`, so a
// plugin that swallows a network error into its own output is still visibly a
// network failure to the host. Modes (MW_DSH_NET_MODE):
//   live    (default) real fetch, logged.
//   fixture serve only responses from MW_DSH_NET_FIXTURES (JSON file); any other
//           URL is refused with a TypeError, exactly like an unreachable host.
//           There is no fallback to the real network in this mode.
//   deny    every fetch is refused.
import { AsyncLocalStorage } from 'node:async_hooks'
import { readFileSync } from 'node:fs'

export const callScope = new AsyncLocalStorage()
const MODE = process.env.MW_DSH_NET_MODE || 'live'
const realFetch = globalThis.fetch
let fixtures = null

function loadFixtures() {
  if (fixtures) return fixtures
  const path = process.env.MW_DSH_NET_FIXTURES
  if (!path) throw new Error('MW_DSH_NET_MODE=fixture requires MW_DSH_NET_FIXTURES')
  fixtures = JSON.parse(readFileSync(path, 'utf8')).responses ?? {}
  return fixtures
}

function fixtureResponse(row) {
  const body = row.body_base64 !== undefined
    ? Buffer.from(row.body_base64, 'base64')
    : Buffer.from(row.json !== undefined ? JSON.stringify(row.json) : String(row.text ?? ''), 'utf8')
  return new Response(body, { status: row.status ?? 200, headers: row.headers ?? {} })
}

function record(entry) {
  const log = callScope.getStore()
  if (log && log.length < 50) log.push(entry)
}

export function installNetwork() {
  if (!['live', 'fixture', 'deny'].includes(MODE)) throw new Error(`unknown MW_DSH_NET_MODE ${MODE}`)
  globalThis.fetch = async function observedFetch(input, init) {
    const url = typeof input === 'string' ? input : (input instanceof URL ? input.href : input.url)
    const started = Date.now()
    if (MODE === 'deny') {
      record({ url, mode: MODE, outcome: 'refused' })
      throw new TypeError(`fetch refused: bridge network mode is deny (${url})`)
    }
    if (MODE === 'fixture') {
      const row = loadFixtures()[url]
      if (!row) {
        record({ url, mode: MODE, outcome: 'no_fixture' })
        throw new TypeError(`fetch refused: no offline fixture for ${url}`)
      }
      if (init?.signal?.aborted) throw init.signal.reason
      record({ url, mode: MODE, outcome: 'fixture', status: row.status ?? 200 })
      return fixtureResponse(row)
    }
    try {
      const res = await realFetch(input, init)
      record({ url, mode: MODE, outcome: 'response', status: res.status, ms: Date.now() - started })
      return res
    } catch (e) {
      record({ url, mode: MODE, outcome: 'error', error: String(e?.name || e).slice(0, 80), ms: Date.now() - started })
      throw e
    }
  }
  return MODE
}
