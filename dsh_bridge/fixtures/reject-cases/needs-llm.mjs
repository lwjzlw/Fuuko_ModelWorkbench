import { defineTool } from '@deepseek-ai/dsh-tools'
export const name = 'needs-llm'
export const inject = ['tools', 'llm']
export function apply(ctx) { ctx.llm.chat() }