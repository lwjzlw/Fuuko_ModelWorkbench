import { Service } from '@deepseek-ai/cordis'
export default class Mine extends Service { static inject = ['tools']; constructor(ctx) { super(ctx, 'mine') } }