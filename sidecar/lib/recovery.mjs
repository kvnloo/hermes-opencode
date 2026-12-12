// Recovery protocol: closed diagnostic kinds returned (never thrown) to the guest, with
// suggestions and the expected signature; batch fail-fast; discovery counted against the
// call budget; UTF-16-surrogate-safe truncation.
// Mirrors hermes_opencode/recovery.py; both are pinned by fixtures/recovery.json.
//
// Budget semantics: search and describe each spend one call. A dispatched tool call
// spends one. A call refused before dispatch (unknown tool, invalid input) is free, so a
// wrong guess never starves the budget; fail-fast bounds the retries instead.

import { resolve, search, signature, suggestNames, validateInput, validateOutput, wrapInput } from "./catalog.mjs"

export const DIAGNOSTIC_KINDS = Object.freeze([
  "ParseError",
  "UnsupportedSyntax",
  "UnknownTool",
  "InvalidToolInput",
  "InvalidToolOutput",
  "InvalidDataValue",
  "ToolCallLimitExceeded",
  "TimeoutExceeded",
  "ToolFailure",
  "ExecutionFailure",
  "Truncated",
])
export const MESSAGE_MAX = 500
export const TRUNCATION_MARKER = "\n// truncated"

// Cut to at most `max` UTF-16 code units, never inside a surrogate pair. The marker is
// appended outside the budget.
export function truncate(s, max) {
  if (s.length <= max) return { text: s, truncated: false }
  let end = max
  const hi = s.charCodeAt(end - 1)
  const lo = s.charCodeAt(end)
  if (end > 0 && hi >= 0xd800 && hi <= 0xdbff && lo >= 0xdc00 && lo <= 0xdfff) end -= 1
  return { text: s.slice(0, end) + TRUNCATION_MARKER, truncated: true }
}

export function diagnostic(kind, message, suggestions = [], expected = null) {
  if (!DIAGNOSTIC_KINDS.includes(kind)) throw new Error(`unknown diagnostic kind: ${kind}`)
  return { ok: false, kind, message: truncate(String(message), MESSAGE_MAX).text, suggestions, expected }
}

const first = (errs) => `${errs[0].path}: ${errs[0].message}`

export class Session {
  constructor(inv, { maxToolCalls, failFastAfter = 2 }) {
    if (!Number.isInteger(maxToolCalls) || maxToolCalls < 0) throw new Error("maxToolCalls must be a non-negative integer")
    this.inv = inv
    this.max = maxToolCalls
    this.failFastAfter = failFastAfter
    this.calls = 0
    this.failures = [] // every failed nested call, even when the script swallowed it
  }

  #fail(name, d) {
    this.failures.push({ id: String(name), diagnostic: d })
    return d
  }

  #spend(name) {
    if (this.calls >= this.max) return this.#fail(name, diagnostic("ToolCallLimitExceeded", `call limit ${this.max} reached`))
    this.calls += 1
    return null
  }

  search(query) {
    const refused = this.#spend(query)
    return refused ?? { ok: true, ids: search(this.inv, query) }
  }

  describe(name) {
    const refused = this.#spend(name)
    if (refused) return refused
    const r = resolve(this.inv, name)
    if (!r.ok) return this.#fail(name, this.#unknown(name, r.suggestions))
    return { ok: true, id: r.contract.id, readOnly: r.contract.readOnly, signature: signature(r.contract) }
  }

  #unknown(name, suggestions) {
    return diagnostic("UnknownTool", `unknown tool ${JSON.stringify(String(name))}`, suggestions)
  }

  async call(name, args, invoke) {
    const r = resolve(this.inv, name)
    if (!r.ok) return this.#fail(name, this.#unknown(name, r.suggestions))
    const c = r.contract
    const errs = validateInput(c, args)
    if (errs.length) {
      const hints = errs.flatMap((e) => (e.unexpected === undefined ? [] : suggestNames(e.declared, e.unexpected)))
      return this.#fail(name, diagnostic("InvalidToolInput", first(errs), [...new Set(hints)], signature(c)))
    }
    const limited = this.#spend(name)
    if (limited) return limited
    let value
    try {
      value = await invoke(c.id, wrapInput(c, args))
    } catch (e) {
      return this.#fail(name, diagnostic("ToolFailure", e?.message ?? e, [], signature(c)))
    }
    const outErrs = validateOutput(c, value)
    if (outErrs.length) return this.#fail(name, diagnostic("InvalidToolOutput", first(outErrs), [], signature(c)))
    return { ok: true, value }
  }

  // Sequential. Stops once `failFastAfter` consecutive failures share a kind; `failFast.first`
  // is the first of those failures, untouched.
  async batch(items, invoke) {
    const results = []
    let streak = 0
    let kind = null
    let head = null
    let failFast = null
    for (const [i, item] of items.entries()) {
      const r = await this.call(item.name, item.args, invoke)
      results.push(r)
      if (r.ok) {
        streak = 0
        kind = null
        continue
      }
      if (r.kind === kind) streak += 1
      else {
        kind = r.kind
        streak = 1
        head = r
      }
      if (streak >= this.failFastAfter) {
        failFast = { kind, after: i, first: head }
        break
      }
    }
    return { ok: failFast === null && results.every((r) => r.ok), results, skipped: items.length - results.length, failFast }
  }
}
