// Sidecar protocol (one JSON object per line):
//   host -> sidecar  {"type":"run","code":"..."}              first line, once
//   sidecar -> host  {"type":"call","id":N,"name":S,"args":O}  guest called hermes.call
//   host -> sidecar  {"type":"result","id":N,"ok":true,"value":V}
//                    {"type":"result","id":N,"ok":false,"error":S}
//   sidecar -> host  {"type":"done","ok":true,"value":V,"logs":[...]}
//                    {"type":"done","ok":false,"error":{"kind":S,"message":S}}
// The guest sees only `hermes.call(name, args)`. No fetch, fs, process or timers.
import { createInterface } from "node:readline"
import { Host, Runtime } from "psychoscript"

const send = (msg) => process.stdout.write(JSON.stringify(msg) + "\n")
const pending = new Map()
let nextId = 1
let started = false

const runtime = Runtime.make({
  globals: () => ({
    hermes: {
      call: Host.fn(
        ([name, args]) =>
          new Promise((resolve, reject) => {
            const id = nextId++
            pending.set(id, { resolve, reject })
            send({ type: "call", id, name: String(name), args: args ?? {} })
          }),
        { type: "async" },
      ),
    },
  }),
})

async function run(code) {
  try {
    const res = await runtime.execute(code)
    if (res.ok) send({ type: "done", ok: true, value: res.value ?? null, logs: res.logs ?? [] })
    else send({ type: "done", ok: false, error: { kind: res.error.kind, message: res.error.message } })
  } catch (e) {
    send({ type: "done", ok: false, error: { kind: "SidecarError", message: String(e?.message ?? e) } })
  }
  process.exit(0)
}

const rl = createInterface({ input: process.stdin })
rl.on("line", (line) => {
  let msg
  try {
    msg = JSON.parse(line)
  } catch {
    send({ type: "done", ok: false, error: { kind: "ProtocolError", message: "invalid JSON line" } })
    process.exit(1)
  }
  if (msg.type === "run" && !started) {
    started = true
    run(String(msg.code))
  } else if (msg.type === "result") {
    const p = pending.get(msg.id)
    if (!p) return
    pending.delete(msg.id)
    if (msg.ok) p.resolve(msg.value)
    else p.reject(new Error(String(msg.error)))
  }
})
