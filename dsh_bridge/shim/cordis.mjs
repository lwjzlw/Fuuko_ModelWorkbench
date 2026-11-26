// Runtime stand-in for @deepseek-ai/cordis. Pure-tool plugins import it only
// for types, which Node type stripping erases. A runtime import of Service
// means the plugin provides a service (class form) and is out of scope.
export class Service {
  constructor() {
    const err = new Error('class-form Cordis services are not supported by the DSH tool bridge')
    err.code = 'unsupported_host_api'
    throw err
  }
}
export default {}
