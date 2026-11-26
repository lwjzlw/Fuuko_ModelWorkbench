// Module resolution hooks for the DSH tool bridge. Only the two host modules
// a pure-tool plugin needs at runtime are mapped to local shims; every other
// @deepseek-ai/* runtime import is a host service this bridge does not carry
// and fails with a structured code instead of a missing-module crash.
const SHIMS = {
  '@deepseek-ai/cordis': new URL('./shim/cordis.mjs', import.meta.url).href,
  '@deepseek-ai/dsh-tools': new URL('./shim/dsh-tools.mjs', import.meta.url).href,
  // Refusing stand-in: Remote services throw unsupported_host_api when constructed.
  '@deepseek-ai/dsh-typert-protocol': new URL('./shim/dsh-typert-protocol.mjs', import.meta.url).href,
}

export async function resolve(specifier, context, nextResolve) {
  if (Object.hasOwn(SHIMS, specifier)) return { url: SHIMS[specifier], shortCircuit: true }
  if (specifier.startsWith('@deepseek-ai/')) {
    const err = new Error(`unsupported_dependency: ${specifier} is a DSH host module not provided by the bridge`)
    err.code = 'ERR_DSH_UNSUPPORTED_DEPENDENCY'
    throw err
  }
  return nextResolve(specifier, context)
}
