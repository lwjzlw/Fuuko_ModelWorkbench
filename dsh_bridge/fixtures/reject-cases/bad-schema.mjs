import { defineTool } from '@deepseek-ai/dsh-tools'
export const name = 'bad-schema'
export const inject = ['tools']
export function apply(ctx) {
  ctx.tools.register(defineTool({ name: 'x', description: 'x', parameters: { a: { type: 'string', pattern: '^a' } }, output: { schema: { type: 'null' } }, async execute() { return null } }))
}