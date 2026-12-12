"""Host side of the sidecar protocol (see sidecar/run.mjs): JSON lines on stdio, with limits.

Every error names the last nested call that was started, because a crashed or timed-out
script may or may not have completed it (v1 keeps no durable nested-effect records).
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

_EOF = object()


@dataclass(frozen=True)
class Limits:
    max_calls: int = 50
    wall_seconds: float = 30.0
    max_output_bytes: int = 256 * 1024


class Bridge:
    def __init__(self, cmd: list[str], dispatch: Callable[[str, dict], Any], limits: Limits = Limits()):
        self.cmd = cmd
        self.dispatch = dispatch
        self.limits = limits
        self.proc: subprocess.Popen | None = None
        self._last: dict | None = None

    def run(self, code: str) -> dict:
        deadline = time.monotonic() + self.limits.wall_seconds
        self.proc = subprocess.Popen(
            self.cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1
        )
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, args=(self.proc.stdout, lines), daemon=True).start()
        try:
            return self._loop(code, lines, deadline)
        finally:
            self._kill()

    def _loop(self, code: str, lines: queue.Queue, deadline: float) -> dict:
        self._send({"type": "run", "code": code})
        calls = 0
        received = 0
        while True:
            try:
                line = lines.get(timeout=max(deadline - time.monotonic(), 0))
            except queue.Empty:
                return self._fail("wall_timeout", f"script exceeded {self.limits.wall_seconds:g}s")
            if line is _EOF:
                return self._fail("sidecar_exited", "sidecar exited before finishing the script")
            received += len(line.encode())
            if received > self.limits.max_output_bytes:
                return self._fail("output_too_large", f"output exceeded {self.limits.max_output_bytes} bytes")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                return self._fail("protocol_error", "sidecar sent a line that is not JSON")
            kind = msg.get("type")
            if kind == "done":
                if msg.get("ok"):
                    return {"ok": True, "value": msg.get("value"), "logs": msg.get("logs", [])}
                err = msg.get("error") or {}
                return self._fail("script_error", f"{err.get('kind', 'Error')}: {err.get('message', '')}")
            if kind != "call":
                return self._fail("protocol_error", f"unexpected message type {kind!r}")
            if calls >= self.limits.max_calls:
                return self._fail("max_calls", f"more than {self.limits.max_calls} nested calls")
            calls += 1
            self._last = {"id": msg["id"], "name": msg["name"]}
            self._send(self._answer(msg))

    def _answer(self, msg: dict) -> dict:
        try:
            value = self.dispatch(msg["name"], msg.get("args") or {})
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    pass
            return {"type": "result", "id": msg["id"], "ok": True, "value": value}
        except Exception as e:
            return {"type": "result", "id": msg["id"], "ok": False, "error": str(e) or type(e).__name__}

    def _fail(self, error: str, message: str) -> dict:
        last = self._last
        tail = f"; last nested call started: {last['name']} (#{last['id']})" if last else "; no nested call had started"
        return {"ok": False, "error": error, "message": message + tail, "last_call": last}

    def _send(self, msg: dict) -> None:
        try:
            self.proc.stdin.write(json.dumps(msg) + "\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, ValueError):
            pass

    @staticmethod
    def _pump(stream, lines: queue.Queue) -> None:
        for line in stream:
            lines.put(line)
        lines.put(_EOF)

    def _kill(self) -> None:
        p = self.proc
        if p is None:
            return
        if p.poll() is None:
            p.kill()
        p.wait()
