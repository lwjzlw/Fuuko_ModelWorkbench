// Runtime stand-in for @deepseek-ai/dsh-typert-protocol.
// The bridge has no Cordis service registry, Typert gateway or settings UI, so
// a Remote service can never be provided. Constructing one fails with a
// structured unsupported_host_api error. Plugins that catch this and fall
// back (e.g. dsh-live-data's settings service) keep their tools; plugins that
// do not catch it fail at load with unsupported_host_api. Nothing is emulated.
function refuse(what) {
  const err = new Error(`${what} is not provided by the DSH tool bridge (no Cordis services / Typert gateway)`)
  err.code = 'unsupported_host_api'
  return err
}

export class TypertRemoteService {
  constructor() { throw refuse('TypertRemoteService') }
}

export function Remote() { throw refuse('@Remote') }
export function bindTypertRemote() { throw refuse('bindTypertRemote') }
export default {}
