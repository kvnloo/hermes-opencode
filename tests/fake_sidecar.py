"""Stand-in for sidecar/run.mjs. The `code` field picks a behaviour; no JS is run."""

import json
import sys
import time


def send(msg):
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def call(i, name="tool"):
    send({"type": "call", "id": i, "name": f"{name}_{i}", "args": {"i": i}})
    reply = json.loads(sys.stdin.readline())
    return reply


run = json.loads(sys.stdin.readline())
mode = run["code"]
if mode.startswith("calls:"):
    n = int(mode.split(":")[1])
    for i in range(1, n + 1):
        call(i)
    send({"type": "done", "ok": True, "value": n, "logs": []})
elif mode == "hang":
    call(1)
    time.sleep(60)
elif mode == "big":
    call(1)
    send({"type": "done", "ok": True, "value": "x" * 400_000, "logs": []})
elif mode == "echo":
    r = call(1, "echo")
    send({"type": "done", "ok": r["ok"], "value": r.get("value"), "error": {"kind": "HostError", "message": r.get("error")}, "logs": []})
