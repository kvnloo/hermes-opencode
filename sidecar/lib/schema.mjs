// JSON Schema -> TypeScript renderer (three-state) and a small validator.
// Mirrors hermes_opencode/schema.py; both are pinned by fixtures/*.json.
//
//   known-empty   `{}`       an object schema with no members
//   unrecoverable `unknown`  missing / `true` / unresolved $ref / cycle / budget exhausted
//   impossible    `never`    `false`, empty enum, intersection with `never`
//
// Budget: one shared {work, out} per render. Every node costs 1 work; every leaf and
// property key spends output chars. When either runs out, nodes degrade to `unknown`
// and the result ends with ` // truncated`.
// Limits: literals are strings, booleans, null and integers; object keys that look like
// integers are not order-stable in JS, so fixtures avoid them.

export const DEFAULT_BUDGET = { work: 2000, out: 4000 }
export const TRUNCATED = " // truncated"
const IDENT = /^[A-Za-z_$][A-Za-z0-9_$]*$/
const UNION = 0
const INTER = 1
const ATOM = 2

export const isObj = (x) => x !== null && typeof x === "object" && !Array.isArray(x)
const key = (k) => (IDENT.test(k) ? k : JSON.stringify(k))
const wrap = ([t, p], min) => (p < min ? `(${t})` : t)

export function resolveRef(ref, root) {
  if (typeof ref !== "string" || !ref.startsWith("#")) return undefined
  if (ref === "#") return root
  if (!ref.startsWith("#/")) return undefined
  let cur = root
  for (const raw of ref.slice(2).split("/")) {
    const k = raw.replaceAll("~1", "/").replaceAll("~0", "~")
    if (cur === null || typeof cur !== "object" || !Object.hasOwn(cur, k)) return undefined
    cur = cur[k]
  }
  return cur
}

export function makeCtx(budget = {}) {
  return {
    root: undefined,
    maxWork: budget.work ?? DEFAULT_BUDGET.work,
    maxOut: budget.out ?? DEFAULT_BUDGET.out,
    work: 0,
    used: 0,
    truncated: false,
  }
}

const leaf = (ctx, t) => {
  ctx.used += t.length
  return [t, ATOM]
}
const degrade = (ctx) => {
  ctx.truncated = true
  return ["unknown", ATOM]
}

function union(parts) {
  const seen = []
  for (const p of parts) if (p[0] !== "never" && !seen.some((s) => s[0] === p[0])) seen.push(p)
  if (seen.some((s) => s[0] === "unknown")) return ["unknown", ATOM]
  if (seen.length === 0) return ["never", ATOM]
  if (seen.length === 1) return seen[0]
  return [seen.map((p) => wrap(p, INTER)).join(" | "), UNION]
}

function inter(parts) {
  if (parts.some(([t]) => t === "never")) return ["never", ATOM]
  const keep = []
  for (const p of parts) if (p[0] !== "unknown" && !keep.some((k) => k[0] === p[0])) keep.push(p)
  if (keep.length === 0) return ["unknown", ATOM]
  if (keep.length === 1) return keep[0]
  return [keep.map((p) => wrap(p, INTER)).join(" & "), INTER]
}

const literal = (ctx, v) =>
  v === null || ["string", "number", "boolean"].includes(typeof v) ? leaf(ctx, JSON.stringify(v)) : ["unknown", ATOM]

export function node(s, ctx, refs = []) {
  if (ctx.work++ >= ctx.maxWork || ctx.used >= ctx.maxOut) return degrade(ctx)
  if (s === false) return leaf(ctx, "never")
  if (!isObj(s)) return leaf(ctx, "unknown")
  if (s.$ref !== undefined) {
    // Cycle key: a ref already being expanded on the current path. A sibling that
    // repeats the same ref is not on the path, so it renders normally.
    if (refs.includes(s.$ref)) return leaf(ctx, "unknown")
    const target = resolveRef(s.$ref, ctx.root)
    if (target === undefined) return leaf(ctx, "unknown")
    const { $ref, ...rest } = s
    const t = node(target, ctx, [...refs, s.$ref])
    return Object.keys(rest).length ? inter([t, node(rest, ctx, refs)]) : t
  }
  const parts = []
  const own = ownType(s, ctx, refs)
  if (own) parts.push(own)
  if (Array.isArray(s.allOf)) for (const sub of s.allOf) parts.push(node(sub, ctx, refs))
  for (const k of ["anyOf", "oneOf"]) {
    if (Array.isArray(s[k])) parts.push(union(s[k].map((sub) => node(sub, ctx, refs))))
  }
  return inter(parts)
}

function ownType(s, ctx, refs) {
  if ("const" in s) return literal(ctx, s.const)
  if (Array.isArray(s.enum)) return union(s.enum.map((v) => literal(ctx, v)))
  let types = s.type
  if (typeof types === "string") types = [types]
  if (!Array.isArray(types)) {
    if (isObj(s.properties) || Array.isArray(s.required) || s.additionalProperties !== undefined) types = ["object"]
    else if (s.items !== undefined || Array.isArray(s.prefixItems)) types = ["array"]
    else return null
  }
  return union(
    types.map((t) => {
      if (t === "string" || t === "boolean" || t === "null") return leaf(ctx, t)
      if (t === "number" || t === "integer") return leaf(ctx, "number")
      if (t === "object") return objectType(s, ctx, refs)
      if (t === "array") return arrayType(s, ctx, refs)
      return leaf(ctx, "unknown")
    }),
  )
}

function objectType(s, ctx, refs) {
  const props = isObj(s.properties) ? s.properties : {}
  const req = Array.isArray(s.required) ? s.required.filter((k) => typeof k === "string") : []
  const members = []
  let overflow = false
  for (const k of Object.keys(props)) {
    if (ctx.used >= ctx.maxOut) {
      overflow = true
      break
    }
    ctx.used += k.length
    members.push(`${key(k)}${req.includes(k) ? "" : "?"}: ${node(props[k], ctx, refs)[0]}`)
  }
  if (!overflow) for (const k of req) if (!Object.hasOwn(props, k)) members.push(`${key(k)}: unknown`)
  const ap = s.additionalProperties
  if (overflow) {
    ctx.truncated = true
    members.push("[key: string]: unknown")
  } else if (ap === true) members.push("[key: string]: unknown")
  else if (isObj(ap)) members.push(`[key: string]: ${node(ap, ctx, refs)[0]}`)
  return [members.length ? `{ ${members.join("; ")} }` : "{}", ATOM]
}

function arrayType(s, ctx, refs) {
  const item = (x) => (x === undefined || x === true ? leaf(ctx, "unknown") : node(x, ctx, refs))
  if (Array.isArray(s.prefixItems)) {
    const elems = s.prefixItems.map((x) => item(x)[0])
    if (s.items === false) return [`[${elems.join(", ")}]`, ATOM]
    return [`[${[...elems, `...${wrap(item(s.items), ATOM)}[]`].join(", ")}]`, ATOM]
  }
  return [`${wrap(item(s.items), ATOM)}[]`, ATOM]
}

// Render one schema document. `root` is the document `$ref`s resolve against.
export function renderType(schema, budget = {}, root = schema) {
  const ctx = makeCtx(budget)
  ctx.root = root
  return node(schema, ctx)[0] + (ctx.truncated ? TRUNCATED : "")
}

// ---- validation ----

const typeOf = (v) => (v === null ? "null" : Array.isArray(v) ? "array" : typeof v)
const json = (v) => JSON.stringify(v)
const matches = (t, v) => (t === "integer" ? Number.isInteger(v) : t === "number" ? typeof v === "number" : typeOf(v) === t)
function equal(a, b) {
  if (a === b) return true
  if (typeof a !== "object" || typeof b !== "object" || a === null || b === null) return false
  if (Array.isArray(a) !== Array.isArray(b)) return false
  const ka = Object.keys(a)
  return ka.length === Object.keys(b).length && ka.every((k) => Object.hasOwn(b, k) && equal(a[k], b[k]))
}

// Returns [{path, message, unexpected?, declared?}]; empty means valid.
export function validate(schema, value, root = schema) {
  const errs = []
  check(schema, value, "$", root, 0, errs)
  return errs
}

function check(s, v, p, root, hops, errs) {
  if (s === false) return void errs.push({ path: p, message: "not allowed" })
  if (!isObj(s)) return
  if (s.$ref !== undefined && hops < 32) {
    const t = resolveRef(s.$ref, root)
    if (t !== undefined) check(t, v, p, root, hops + 1, errs)
  }
  const ok = (sub) => {
    const e = []
    check(sub, v, p, root, hops, e)
    return e.length === 0
  }
  if (Array.isArray(s.allOf)) for (const sub of s.allOf) check(sub, v, p, root, hops, errs)
  if (Array.isArray(s.anyOf) && !s.anyOf.some(ok)) errs.push({ path: p, message: "does not match any allowed shape" })
  if (Array.isArray(s.oneOf)) {
    const n = s.oneOf.filter(ok).length
    if (n !== 1) errs.push({ path: p, message: n === 0 ? "does not match any allowed shape" : "matches more than one shape" })
  }
  if ("const" in s && !equal(s.const, v)) errs.push({ path: p, message: `must equal ${json(s.const)}` })
  if (Array.isArray(s.enum) && !s.enum.some((e) => equal(e, v)))
    errs.push({ path: p, message: `must be one of ${s.enum.map(json).join(", ")}` })
  const types = typeof s.type === "string" ? [s.type] : s.type
  if (Array.isArray(types) && !types.some((t) => matches(t, v))) {
    errs.push({ path: p, message: `expected ${types.join(" | ")}, got ${typeOf(v)}` })
    return
  }
  if (isObj(v)) {
    const props = isObj(s.properties) ? s.properties : {}
    if (Array.isArray(s.required)) for (const k of s.required) if (!Object.hasOwn(v, k)) errs.push({ path: `${p}.${k}`, message: "required" })
    for (const k of Object.keys(v)) {
      if (Object.hasOwn(props, k)) check(props[k], v[k], `${p}.${k}`, root, hops, errs)
      else if (s.additionalProperties === false)
        errs.push({ path: `${p}.${k}`, message: "unexpected property", unexpected: k, declared: Object.keys(props) })
      else if (isObj(s.additionalProperties)) check(s.additionalProperties, v[k], `${p}.${k}`, root, hops, errs)
    }
  } else if (Array.isArray(v)) {
    const pre = Array.isArray(s.prefixItems) ? s.prefixItems : []
    v.forEach((x, i) => {
      if (i < pre.length) check(pre[i], x, `${p}[${i}]`, root, hops, errs)
      else if (s.items !== undefined && !Array.isArray(s.items)) check(s.items, x, `${p}[${i}]`, root, hops, errs)
    })
  }
}
