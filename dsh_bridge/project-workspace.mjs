// Native DSH first-use workspace registration. The server's working directory
// alone does not set its GUI default, which otherwise points into Documents.
export const name = 'mw-project-workspace';
export const inject = ['workspaceRegistry'];

export async function apply(ctx, config) {
  await ctx.workspaceRegistry.initializeDefault(() => Promise.resolve(config.workspace));
}
