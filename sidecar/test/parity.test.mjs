// Guest half of the host/guest parity suite. tests/test_parity.py runs the same fixtures
// through the Python host; a fixture edit that only one side honours fails that side.
import { test } from "node:test"
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { fileURLToPath } from "node:url"
import { buildInventory, ContractError, inputOf, normalize, renderPrompt, search, signature, validateInput, wrapInput } from "../lib/catalog.mjs"
import { DIAGNOSTIC_KINDS, Session, truncate } from "../lib/recovery.mjs"
import { renderType, validate } from "../lib/schema.mjs"

const fx = (name) => JSON.parse(readFileSync(fileURLToPath(new URL(`../../fixtures/${name}.json`, import.meta.url)), "utf8"))
const render = fx("render")
const verdicts = fx("validate")
const catalog = fx("catalog")
const recovery = fx("recovery")

const inv = buildInventory(catalog.contracts)
const byId = (id) => inv.byId.get(id)
const lines = (errs) => errs.map((e) => `${e.path}: ${e.message}`)

// Fisher-Yates with a fixed LCG so the shuffles are reproducible.
function shuffled(xs, seed) {
  const out = [...xs]
  let s = seed
  for (let i = out.length - 1; i > 0; i--) {
    s = (s * 1103515245 + 12345) % 2147483648
    const j = s % (i + 1)
    ;[out[i], out[j]] = [out[j], out[i]]
  }
  return out
}

for (const f of render) {
  test(`render: ${f.name}`, () => assert.equal(renderType(f.schema, f.budget ?? {}), f.ts))
}
for (const f of verdicts) {
  test(`validate: ${f.name}`, () => assert.deepEqual(lines(validate(f.schema, f.value)), f.errors))
}

test("T-L2P-02 signature requires q for allOf input, never ()", () => {
  assert.equal(signature(byId("x.find")), catalog.signatures["x.find"])
})
test("T-L2P-03 signatures match fixtures; each document keeps its own $ref namespace", () => {
  for (const [id, sig] of Object.entries(catalog.signatures)) assert.equal(signature(byId(id)), sig, id)
})
test("T-L2P-11 wrapper optionality is preserved", () => {
  assert.match(signature(byId("web.fetch-page")), /\(args\?: /)
  assert.match(signature(byId("web.search")), /\(args: /)
})
test("wrapper and omitted args build the host payload", () => {
  for (const w of catalog.wrapped_payloads) assert.deepEqual(wrapInput(byId(w.id), w.omitted ? undefined : w.args), w.payload)
})
test("input verdicts follow the contract", () => {
  for (const v of catalog.input_verdicts) assert.deepEqual(lines(validateInput(byId(v.id), v.omitted ? undefined : v.args)), v.errors, v.id)
})
test("inputOf resolves the wrapped property against the input document", () => {
  assert.deepEqual(inputOf(byId("web.search")).schema.required, ["q"])
})
test("signature budget is shared across input and output", () => {
  const big = { type: "object", properties: Object.fromEntries(["a", "b", "c", "d"].map((k) => [k, { type: "string" }])) }
  const sig = signature({ id: "m.big", inputSchema: big, outputSchema: big, readOnly: true }, { out: 10 })
  assert.ok(sig.endsWith("// truncated"), sig)
})

test("T-L2P-04 catalog bytes do not depend on insertion order", () => {
  const want = [renderPrompt(inv), inv.contracts.map((c) => signature(c)).join("\n")]
  for (const seed of [1, 2, 3, 4, 5]) {
    const other = buildInventory(shuffled(catalog.contracts, seed))
    assert.deepEqual([renderPrompt(other), other.contracts.map((c) => signature(c)).join("\n")], want)
  }
  assert.deepEqual(inv.contracts.map((c) => c.id), catalog.ids_sorted)
})
test("T-L2P-05 empty inventory emits zero bytes", () => assert.equal(renderPrompt(buildInventory([])), ""))
test("prompt is the fixture bytes", () => assert.equal(renderPrompt(inv), catalog.prompt))
test("T-L2P-06 adding a tool never hides a visible namespace", () => {
  const visible = (i) => new Set(renderPrompt(i).split("\nNamespaces: ")[1]?.split(", ") ?? [])
  let cur = []
  let prev = visible(buildInventory(cur))
  for (const c of shuffled(catalog.contracts, 7)) {
    cur = [...cur, c]
    const next = visible(buildInventory(cur))
    for (const n of prev) assert.ok(next.has(n), `${n} vanished after adding ${c.id}`)
    prev = next
  }
})
test("T-L2P-09 duplicate ids are a build error", () => {
  const dup = [catalog.contracts[0], { ...catalog.contracts[0] }]
  assert.throws(() => buildInventory(dup), ContractError)
})
test("bad contracts are rejected at the boundary", () => {
  const ok = { id: "a.b", inputSchema: {}, readOnly: true }
  for (const bad of [{ ...ok, id: "bare" }, { ...ok, readOnly: "yes" }, { id: "a.b", readOnly: true }, { ...ok, wrapper: { key: "k" } }])
    assert.throws(() => buildInventory([bad]), ContractError)
})
test("T-L2P-12 search treats camel, snake, kebab and dots the same", () => {
  for (const s of catalog.searches) assert.deepEqual(search(inv, s.q), s.ids, JSON.stringify(s.q))
  for (const n of catalog.normalize) assert.deepEqual(normalize(n.in), n.out, n.in)
})

// ---- recovery ----

const rinv = buildInventory(recovery.contracts)
const reply = (replies) => {
  const queue = [...replies]
  const state = { n: 0 }
  const invoke = async () => {
    state.n += 1
    const r = queue.shift()
    if (r === undefined) throw new Error("fixture ran out of replies")
    if ("error" in r) throw new Error(r.error)
    return r.value
  }
  return { invoke, state }
}

test("diagnostic kinds are the closed set", () => assert.deepEqual([...DIAGNOSTIC_KINDS], recovery.diagnostic_kinds))
for (const f of recovery.calls) {
  test(`call: ${f.name}`, async () => {
    const s = new Session(rinv, { maxToolCalls: 50 })
    const { invoke, state } = reply(f.replies)
    assert.deepEqual(await s.call(f.id, f.args, invoke), f.expect)
    assert.equal(state.n, f.dispatched)
    assert.equal(s.failures.length, f.expect.ok ? 0 : 1)
  })
}
for (const f of recovery.batches) {
  test(`batch: ${f.name}`, async () => {
    const s = new Session(rinv, { maxToolCalls: 50 })
    const { invoke, state } = reply(f.replies)
    const r = await s.batch(f.items, invoke)
    assert.deepEqual(r.results.map((x) => (x.ok ? "ok" : x.kind)), f.kinds)
    assert.equal(r.skipped, f.skipped)
    assert.equal(state.n, f.dispatched)
    assert.deepEqual(r.failFast, f.failFast)
    assert.equal(s.failures.length, r.results.filter((x) => !x.ok).length)
  })
}
test("discovery calls are counted against maxToolCalls", async () => {
  const s = new Session(rinv, { maxToolCalls: recovery.budget.max })
  const kinds = recovery.budget.ops.map(([op, arg]) => {
    const r = s[op](arg)
    return r.ok ? "ok" : r.kind
  })
  assert.deepEqual(kinds, recovery.budget.kinds)
})
test("describe returns the signature the validator uses", () => {
  const s = new Session(rinv, { maxToolCalls: 5 })
  assert.equal(s.describe("fs.readFile").signature, signature(rinv.byId.get("fs.readFile")))
})
for (const f of recovery.truncate) {
  test(`T-L2P-13 truncate(${JSON.stringify(f.s)}, ${f.max}) is surrogate-safe`, () => {
    assert.deepEqual(truncate(f.s, f.max), { text: f.text, truncated: f.truncated })
  })
}
