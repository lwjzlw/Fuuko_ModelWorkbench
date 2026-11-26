// Controlled fixture written against the official tool contract
// (docs/cookbook/adding-a-tool.md @ f3803c9). TypeScript is run via Node type stripping.
import type { Context } from '@deepseek-ai/cordis'
import { defineTool } from '@deepseek-ai/dsh-tools'

export const name = 'pure-text-tools'
export const inject = ['tools']

interface Config { prefix?: string }

export function apply(ctx: Context, config: Config = {}): void {
  let disposed = false
  ctx.effect(() => () => { disposed = true })

  ctx.tools.register(defineTool({
    name: 'word_count',
    description: 'Count words and characters in a text.',
    parameters: {
      text: { type: 'string', required: true, description: 'Input text' },
      unique: { type: 'boolean' },
    },
    output: {
      schema: {
        type: 'object', additionalProperties: false,
        properties: { words: { type: 'integer', required: true }, chars: { type: 'integer', required: true }, label: { type: 'string', required: true } },
      },
      render: (_args, value) => [{ type: 'text', text: `${value.label}${value.words} words` }],
    },
    async execute(args, exec) {
      if (exec.signal.aborted) throw new Error('aborted')
      const parts = args.text.split(/\s+/).filter(Boolean)
      const words = args.unique ? new Set(parts).size : parts.length
      return { words, chars: [...args.text].length, label: config.prefix ?? '' }
    },
  }))

  ctx.tools.register(defineTool({
    name: 'sleep_ms',
    description: 'Wait for the given milliseconds, honoring cancellation.',
    parameters: { ms: { type: 'integer', required: true } },
    output: { schema: { type: 'object', additionalProperties: false, properties: { slept: { type: 'integer', required: true } } } },
    execute(args, exec) {
      return new Promise((resolve, reject) => {
        const t = setTimeout(() => resolve({ slept: args.ms }), args.ms)
        exec.signal.addEventListener('abort', () => { clearTimeout(t); reject(new Error('aborted')) })
      })
    },
  }))

  ctx.tools.register(defineTool({
    name: 'repeat',
    description: 'Repeat a string n times (used to exercise the output cap).',
    parameters: { s: { type: 'string', required: true }, n: { type: 'integer', required: true } },
    output: { schema: { type: 'string' } },
    async execute(args) { return args.s.repeat(args.n) },
  }))

  ctx.tools.register(defineTool({
    name: 'bad_output',
    description: 'Returns a value that violates its output schema.',
    parameters: {},
    output: { schema: { type: 'object', additionalProperties: false, properties: { n: { type: 'integer', required: true } } } },
    async execute() { return { n: 'not-a-number' } as unknown as { n: number } },
  }))

  ctx.tools.register(defineTool({
    name: 'fail',
    description: 'Throws an infrastructure error.',
    parameters: { message: { type: 'string', required: true } },
    output: { schema: { type: 'null' } },
    async execute(args) { throw new Error(args.message) },
  }))

  ctx.tools.register(defineTool({
    name: 'disposed_flag',
    description: 'Reports whether the plugin effect disposer ran (always false while loaded).',
    parameters: {},
    output: { schema: { type: 'boolean' } },
    async execute() { return disposed },
  }))
}
