// Minimal stand-in for the `defineTool` export of @deepseek-ai/dsh-tools
// (DSH baseline f3803c96974ad4a94195fb97e5c637e9c2a3afe3, docs/cookbook/adding-a-tool.md).
// It is NOT the official package. It implements only the subset this bridge
// supports: ParameterSchemaSpec / ValueSchemaSpec nodes built from
// type/required/description/enum/items/properties/additionalProperties.
// Any other schema keyword is rejected at registration, never silently ignored.

// 'json' = any JSON value (official dsh-tools 0.2.1-rc.2 types/schema.js accepts it).
const TYPES = new Set(['string', 'number', 'integer', 'boolean', 'array', 'object', 'null', 'json'])
const KEYS = new Set(['type', 'required', 'description', 'enum', 'items', 'properties', 'additionalProperties', 'default'])

export class BridgeSchemaError extends Error {
  constructor(message) { super(message); this.code = 'unsupported_schema' }
}

export class BridgeValidationError extends Error {
  constructor(code, message) { super(message); this.code = code }
}

function checkNode(node, path) {
  if (node === null || typeof node !== 'object' || Array.isArray(node)) throw new BridgeSchemaError(`${path}: schema node must be an object`)
  for (const key of Object.keys(node)) {
    if (!KEYS.has(key)) throw new BridgeSchemaError(`${path}: unsupported schema keyword ${JSON.stringify(key)}`)
  }
  if (!TYPES.has(node.type)) throw new BridgeSchemaError(`${path}: unsupported or missing type ${JSON.stringify(node.type)}`)
  if (node.enum !== undefined && !Array.isArray(node.enum)) throw new BridgeSchemaError(`${path}: enum must be an array`)
  if (node.type === 'array') {
    if (node.items === undefined) throw new BridgeSchemaError(`${path}: array needs items`)
    checkNode(node.items, `${path}[]`)
  }
  if (node.type === 'object') {
    for (const [k, child] of Object.entries(node.properties ?? {})) checkNode(child, `${path}.${k}`)
    // Official contract: explicit object nodes declare additionalProperties true|false
    // (the implicit parameter root is built by rootNode() and never checked here).
    if (typeof node.additionalProperties !== 'boolean') {
      throw new BridgeSchemaError(`${path}: additionalProperties must be explicitly true or false`)
    }
  }
}

function typeOk(type, value) {
  switch (type) {
    case 'string': return typeof value === 'string'
    case 'number': return typeof value === 'number' && Number.isFinite(value)
    case 'integer': return Number.isInteger(value)
    case 'boolean': return typeof value === 'boolean'
    case 'null': return value === null
    // Values reach validation as JSON snapshots, so any defined value is JSON.
    case 'json': return value !== undefined
    case 'array': return Array.isArray(value)
    case 'object': return value !== null && typeof value === 'object' && !Array.isArray(value)
    default: return false
  }
}

function validateValue(node, value, path, code, rootOpen = false) {
  if (!typeOk(node.type, value)) throw new BridgeValidationError(code, `${path}: expected ${node.type}`)
  if (node.enum !== undefined && !node.enum.includes(value)) throw new BridgeValidationError(code, `${path}: value not in enum`)
  if (node.type === 'array') value.forEach((item, i) => validateValue(node.items, item, `${path}[${i}]`, code))
  if (node.type === 'object') {
    const props = node.properties ?? {}
    for (const [k, child] of Object.entries(props)) {
      if (value[k] === undefined) {
        if (child.required) throw new BridgeValidationError(code, `${path}.${k}: required`)
        continue
      }
      validateValue(child, value[k], `${path}.${k}`, code)
    }
    // Explicit object nodes default to closed in this bridge only when declared false;
    // the implicit parameter root stays open (official contract).
    if (!rootOpen && node.additionalProperties === false) {
      for (const k of Object.keys(value)) {
        if (!(k in props)) throw new BridgeValidationError(code, `${path}.${k}: unexpected property`)
      }
    }
  }
}

function toJsonSchema(node) {
  // 'json' (any value) has no JSON Schema type keyword: emit an unconstrained schema.
  const out = node.type === 'json' ? {} : { type: node.type }
  if (node.description) out.description = node.description
  if (node.enum) out.enum = [...node.enum]
  if (node.type === 'array') out.items = toJsonSchema(node.items)
  if (node.type === 'object') {
    out.properties = {}
    const required = []
    for (const [k, child] of Object.entries(node.properties ?? {})) {
      out.properties[k] = toJsonSchema(child)
      if (child.required) required.push(k)
    }
    if (required.length) out.required = required
    if (node.additionalProperties !== undefined) out.additionalProperties = node.additionalProperties
  }
  return out
}

/** Root parameters map → object node with an open root. */
function rootNode(parameters) {
  return { type: 'object', properties: parameters ?? {} }
}

// Top-level defineTool options accepted. UI presenters are pure display hooks
// and are accepted but unused; options that change execution semantics in the
// official registry (finalizeContent, projectContent, timeoutMs, ...) are rejected.
const DEF_KEYS = new Set(['name', 'description', 'parameters', 'output', 'execute', 'presentCall', 'presentResult', 'isConcurrencySafe'])
const OUTPUT_KEYS = new Set(['schema', 'render', 'presentationMeta'])

export function defineTool(def) {
  if (def === null || typeof def !== 'object') throw new BridgeSchemaError('defineTool expects an object')
  for (const k of Object.keys(def)) if (!DEF_KEYS.has(k)) throw new BridgeSchemaError(`defineTool option ${JSON.stringify(k)} is not supported by the bridge`)
  for (const k of Object.keys(def.output ?? {})) if (!OUTPUT_KEYS.has(k)) throw new BridgeSchemaError(`output.${k} is not supported by the bridge`)
  if (typeof def.name !== 'string' || !/^[A-Za-z0-9_-]{1,64}$/.test(def.name)) throw new BridgeSchemaError('tool name must match [A-Za-z0-9_-]{1,64}')
  if (typeof def.execute !== 'function') throw new BridgeSchemaError(`${def.name}: execute must be a function`)
  const root = rootNode(def.parameters)
  for (const [k, child] of Object.entries(root.properties)) checkNode(child, `${def.name}.parameters.${k}`)
  if (def.output === undefined || def.output.schema === undefined) throw new BridgeSchemaError(`${def.name}: output.schema is required`)
  checkNode(def.output.schema, `${def.name}.output.schema`)
  if (def.output.render !== undefined && typeof def.output.render !== 'function') throw new BridgeSchemaError(`${def.name}: output.render must be a function`)
  return Object.freeze({
    __bridgeTool: true,
    name: def.name,
    description: String(def.description ?? ''),
    inputSchema: { ...toJsonSchema(root), additionalProperties: true },
    validateArgs: args => validateValue(root, args, 'arguments', 'invalid_arguments', true),
    validateOutput: value => validateValue(def.output.schema, value, 'output', 'invalid_output'),
    render: def.output.render,
    execute: def.execute,
  })
}
