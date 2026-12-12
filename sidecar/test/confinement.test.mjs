import { test } from "node:test"
import assert from "node:assert/strict"
import { spawn } from "node:child_process"
import { createInterface } from "node:readline"
import { fileURLToPath } from "node:url"

const RUN = fileURLToPath(new URL("../run.mjs", import.meta.url))

// Drive the sidecar like the host would. `answer(call)` returns the value for each call.
function drive(code, answer = (c) => ({ echo: c.args })) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [RUN], { stdio: ["pipe", "pipe", "inherit"] })
    const calls = []
    createInterface({ input: child.stdout }).on("line", (line) => {
      const msg = JSON.parse(line)
      if (msg.type === "call") {
        calls.push(msg)
        child.stdin.write(JSON.stringify({ type: "result", id: msg.id, ok: true, value: answer(msg) }) + "\n")
      } else if (msg.type === "done") {
        resolve({ done: msg, calls })
      }
    })
    child.on("error", reject)
    child.stdin.write(JSON.stringify({ type: "run", code }) + "\n")
  })
}

test("guest cannot reach fetch, process, setTimeout or fs", async () => {
  const { done } = await drive(
    `return [typeof fetch, typeof process, typeof setTimeout, typeof setInterval, typeof globalThis]`,
  )
  assert.equal(done.ok, true)
  assert.deepEqual(done.value, ["undefined", "undefined", "undefined", "undefined", "undefined"])
})

test("require and import of host modules are refused", async () => {
  for (const mod of ["fs", "node:fs", "child_process", "node:process", "net"]) {
    const { done } = await drive(`return require(${JSON.stringify(mod)})`)
    assert.equal(done.ok, false, mod)
    assert.match(done.error.message, /doesn't provide it/, mod)
  }
})

test("ten serial hermes.call round-trip in one script", async () => {
  const { done, calls } = await drive(`
    const out = []
    for (let i = 0; i < 10; i++) out.push(await hermes.call("tool_" + i, { i }))
    return out
  `)
  assert.equal(done.ok, true)
  assert.equal(calls.length, 10)
  assert.deepEqual(calls.map((c) => c.name), Array.from({ length: 10 }, (_, i) => `tool_${i}`))
  assert.deepEqual(done.value, Array.from({ length: 10 }, (_, i) => ({ echo: { i } })))
})

test("a failed host call throws inside the guest and can be caught", async () => {
  const child = spawn(process.execPath, [RUN], { stdio: ["pipe", "pipe", "inherit"] })
  const done = await new Promise((resolve) => {
    createInterface({ input: child.stdout }).on("line", (line) => {
      const msg = JSON.parse(line)
      if (msg.type === "call") child.stdin.write(JSON.stringify({ type: "result", id: msg.id, ok: false, error: "denied" }) + "\n")
      else if (msg.type === "done") resolve(msg)
    })
    child.stdin.write(JSON.stringify({ type: "run", code: `try { await hermes.call("x", {}) } catch (e) { return String(e.message) }` }) + "\n")
  })
  assert.equal(done.ok, true)
  assert.match(done.value, /denied/)
})
