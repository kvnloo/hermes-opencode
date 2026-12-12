// Contract object, inventory, ranked search, describe and the cache-safe prompt.
// Mirrors hermes_opencode/catalog.py; both are pinned by fixtures/*.json.
//
// Contract: {id: "server.tool", inputSchema, outputSchema?, readOnly, wrapper?: {key, required}, freeform?}
// One object drives the signature the model sees, the validation the runtime runs and
// the suggestions an error returns. Nothing is computed from display strings.
//
// wrapper: the host sends {[key]: args}; the guest passes only `args`, validated against
// inputSchema.properties[key]. wrapper.required=false lets the guest omit `args`.
// freeform: the tool takes one string.

import { isObj, makeCtx, node, TRUNCATED, validate } from "./schema.mjs"

export class ContractError extends Error {}

const ID_RE = /^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/
const cmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0)

function checkContract(c) {
  if (!isObj(c)) throw new ContractError("contract must be an object")
  if (typeof c.id !== "string" || !ID_RE.test(c.id)) throw new ContractError(`bad tool id ${JSON.stringify(c.id)}: want "server.tool"`)
  if (typeof c.readOnly !== "boolean") throw new ContractError(`${c.id}: readOnly must be a boolean`)
  if (c.inputSchema === undefined) throw new ContractError(`${c.id}: inputSchema is required`)
  if (c.wrapper !== undefined && !(isObj(c.wrapper) && typeof c.wrapper.key === "string" && typeof c.wrapper.required === "boolean"))
    throw new ContractError(`${c.id}: wrapper must be {key: string, required: boolean}`)
  if (c.freeform !== undefined && typeof c.freeform !== "boolean") throw new ContractError(`${c.id}: freeform must be a boolean`)
}

// Sorted by id so every byte derived from the inventory is insertion-order independent.
// Duplicate ids are a build error, never silent coalescing.
export function buildInventory(contracts) {
  const byId = new Map()
  for (const c of contracts) {
    checkContract(c)
    if (byId.has(c.id)) throw new ContractError(`duplicate tool id: ${c.id}`)
    byId.set(c.id, c)
  }
  return { contracts: [...byId.values()].sort((a, b) => cmp(a.id, b.id)), byId }
}

// The schema the guest's `args` is checked and rendered against, with its $ref root.
export function inputOf(c) {
  if (!c.wrapper) return { schema: c.inputSchema, root: c.inputSchema }
  const props = isObj(c.inputSchema) && isObj(c.inputSchema.properties) ? c.inputSchema.properties : {}
  return { schema: Object.hasOwn(props, c.wrapper.key) ? props[c.wrapper.key] : undefined, root: c.inputSchema }
}

export const wrapInput = (c, args) => (c.wrapper && args !== undefined ? { [c.wrapper.key]: args } : c.wrapper ? {} : args)

// `server.tool(args: <input>): Promise<<output>>`. Input and output share one budget.
export function signature(c, budget = {}) {
  const ctx = makeCtx(budget)
  let params
  if (c.freeform) params = "input: string"
  else {
    const { schema, root } = inputOf(c)
    ctx.root = root
    const t = node(schema, ctx)[0]
    params = t === "{}" ? "" : `args${c.wrapper && !c.wrapper.required ? "?" : ""}: ${t}`
  }
  ctx.root = c.outputSchema
  const out = c.outputSchema === undefined ? "unknown" : node(c.outputSchema, ctx)[0]
  return `${c.id}(${params}): Promise<${out}>${ctx.truncated ? TRUNCATED : ""}`
}

// Validate the guest's `args`. Returns validator errors; [] is valid.
export function validateInput(c, args) {
  if (args === undefined) return c.wrapper && !c.wrapper.required ? [] : [{ path: "$", message: "required" }]
  if (c.freeform) return typeof args === "string" ? [] : validate({ type: "string" }, args)
  const { schema, root } = inputOf(c)
  return validate(schema, args, root)
}

export function validateOutput(c, value) {
  return c.outputSchema === undefined ? [] : validate(c.outputSchema, value, c.outputSchema)
}

// ---- names ----

// camelCase, snake_case, kebab-case, dots and slashes all become the same lowercase tokens.
export function normalize(s) {
  return String(s)
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1 $2")
    .replace(/[^A-Za-z0-9]+/g, " ")
    .trim()
    .toLowerCase()
    .split(" ")
    .filter(Boolean)
}

function lev(a, b) {
  let prev = Array.from({ length: b.length + 1 }, (_, i) => i)
  for (let i = 1; i <= a.length; i++) {
    const cur = [i]
    for (let j = 1; j <= b.length; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1))
    prev = cur
  }
  return prev[b.length]
}

// Closest ids to a name the model typed. A bare tool name matches by its tool part, so
// an ambiguous bare name lists every server that has it.
export function suggestIds(inv, name, n = 3) {
  const q = String(name).toLowerCase()
  const max = Math.max(2, Math.floor(q.length / 3))
  return inv.contracts
    .map((c) => ({ id: c.id, d: Math.min(lev(q, c.id.toLowerCase()), lev(q, c.id.split(".")[1].toLowerCase())) }))
    .filter((x) => x.d <= max)
    .sort((a, b) => a.d - b.d || cmp(a.id, b.id))
    .slice(0, n)
    .map((x) => x.id)
}

export function suggestNames(declared, name, n = 3) {
  const q = String(name).toLowerCase()
  const max = Math.max(2, Math.floor(q.length / 3))
  return declared
    .map((k) => ({ k, d: lev(q, k.toLowerCase()) }))
    .filter((x) => x.d <= max)
    .sort((a, b) => a.d - b.d || cmp(a.k, b.k))
    .slice(0, n)
    .map((x) => x.k)
}

// Bare names never resolve: they would start failing the day another server adds the same tool.
export function resolve(inv, name) {
  const c = inv.byId.get(name)
  return c ? { ok: true, contract: c } : { ok: false, suggestions: suggestIds(inv, name) }
}

// ---- search ----

// Every query token must match an id token: exact (tool part 3, server part 2) or prefix (1).
// An exact whole-id match adds 10. Ties break by id.
export function search(inv, query, limit = 20) {
  const q = normalize(query)
  if (q.length === 0) return []
  const joined = q.join(" ")
  const scored = []
  for (const c of inv.contracts) {
    const [server, tool] = c.id.split(".").map(normalize)
    let total = 0
    let all = true
    for (const t of q) {
      const best = Math.max(
        ...[
          ...tool.map((x) => (x === t ? 3 : x.startsWith(t) ? 1 : 0)),
          ...server.map((x) => (x === t ? 2 : x.startsWith(t) ? 1 : 0)),
        ],
        0,
      )
      if (best === 0) {
        all = false
        break
      }
      total += best
    }
    if (all) scored.push({ id: c.id, score: total + (normalize(c.id).join(" ") === joined ? 10 : 0) })
  }
  return scored
    .sort((a, b) => b.score - a.score || cmp(a.id, b.id))
    .slice(0, limit)
    .map((x) => x.id)
}

// ---- prompt ----

// Namespaces only, sorted, no counts: the bytes change only when a namespace appears, and
// a namespace never disappears when a tool is added. Empty inventory emits nothing.
export function renderPrompt(inv) {
  const ns = [...new Set(inv.contracts.map((c) => c.id.split(".")[0]))].sort(cmp)
  if (ns.length === 0) return ""
  return [
    "Tool catalog: namespaces only. In the script call `search(query)` to find tools and `describe(id)` for a signature; ids look like `namespace.tool`. Both count as tool calls.",
    `Namespaces: ${ns.join(", ")}`,
  ].join("\n")
}
