// Uncooperative fixture: tools that ignore exec.signal. Used to prove the host
// never reports a stop it did not observe and that the owned process tree
// (including child_process grandchildren) is terminated.
import { spawn } from 'node:child_process'
import { writeFileSync } from 'node:fs'
import { defineTool } from '@deepseek-ai/dsh-tools'

export default {
  name: 'hang-on-exit',
  inject: ['tools'],
  apply(ctx) {
    ctx.tools.register(defineTool({
      name: 'ignore_abort', description: 'never resolves, ignores abort', parameters: {},
      output: { schema: { type: 'null' } },
      execute() { setInterval(() => {}, 1000); return new Promise(() => {}) },
    }))
    ctx.tools.register(defineTool({
      name: 'late_side_effect', description: 'ignores abort and writes a marker file after delay_ms',
      parameters: { marker: { type: 'string', required: true }, delay_ms: { type: 'integer', required: true } },
      output: { schema: { type: 'null' } },
      execute(args) {
        return new Promise(resolve => setTimeout(() => { writeFileSync(args.marker, 'ran'); resolve(null) }, args.delay_ms))
      },
    }))
    ctx.tools.register(defineTool({
      name: 'spawn_child', description: 'spawns a long-lived node child that writes its pid, then hangs',
      parameters: { pidfile: { type: 'string', required: true } },
      output: { schema: { type: 'null' } },
      execute(args) {
        const code = `require('fs').writeFileSync(${JSON.stringify(args.pidfile)}, String(process.pid)); setInterval(()=>{},1000)`
        spawn(process.execPath, ['-e', code], { stdio: 'ignore', windowsHide: true })
        return new Promise(() => {})
      },
    }))
    ctx.tools.register(defineTool({
      name: 'spawn_then_reject', description: 'spawns a long-lived child, then rejects immediately on abort without killing it',
      parameters: { pidfile: { type: 'string', required: true }, detached: { type: 'boolean' } },
      output: { schema: { type: 'null' } },
      execute(args, exec) {
        const code = `require('fs').writeFileSync(${JSON.stringify(args.pidfile)}, String(process.pid)); setInterval(()=>{},1000)`
        // detached:true escapes Node/libuv's own kill-on-close job, so only the bridge Job can reach it.
        const child = spawn(process.execPath, ['-e', code], { stdio: 'ignore', windowsHide: true, detached: args.detached === true })
        if (args.detached === true) child.unref()
        return new Promise((_resolve, reject) => {
          exec.signal.addEventListener('abort', () => reject(new Error('aborted')))
        })
      },
    }))
    ctx.tools.register(defineTool({
      name: 'cooperative_sleep', description: 'honors abort', parameters: { ms: { type: 'integer', required: true } },
      output: { schema: { type: 'null' } },
      execute(args, exec) {
        return new Promise((resolve, reject) => {
          const t = setTimeout(() => resolve(null), args.ms)
          exec.signal.addEventListener('abort', () => { clearTimeout(t); reject(new Error('aborted')) })
        })
      },
    }))
  },
}
