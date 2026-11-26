Controlled reject fixtures for dsh_bridge (no network, no credentials).
Each .mjs file is a minimal plugin that must be refused with a specific structured error code:
  needs-llm.mjs        -> unsupported_service   (inject: ['tools','llm'])
  ctx-extra.mjs        -> unsupported_host_api  (touches ctx.jobs)
  host-import.mjs      -> unsupported_dependency (runtime import of a DSH host module)
  class-service.mjs    -> unsupported_plugin_form (class-form Service)
  bad-schema.mjs       -> unsupported_schema    (schema keyword not in bridge subset)
  hang-on-exit.mjs     -> loads fine; tool ignores abort (exercises timeout + process cleanup)
