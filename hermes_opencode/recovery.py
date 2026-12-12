"""Recovery protocol: closed diagnostic kinds returned (never raised) to the guest, with
suggestions and the expected signature; batch fail-fast; discovery counted against the
call budget; UTF-16-surrogate-safe truncation.

Mirrors sidecar/lib/recovery.mjs; both are pinned by fixtures/recovery.json.

Budget semantics: search and describe each spend one call. A dispatched tool call spends
one. A call refused before dispatch (unknown tool, invalid input) is free, so a wrong
guess never starves the budget; fail-fast bounds the retries instead.
"""

from __future__ import annotations

from typing import Any, Callable

from .catalog import (
    MISSING,
    Inventory,
    resolve,
    search,
    signature,
    suggest_names,
    validate_input,
    validate_output,
    wrap_input,
)

DIAGNOSTIC_KINDS = (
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
)
MESSAGE_MAX = 500
TRUNCATION_MARKER = "\n// truncated"


def truncate(s: str, limit: int) -> dict:
    """Cut to at most `limit` UTF-16 code units, never inside a surrogate pair. The marker
    is appended outside the budget. Python strings hold code points, so count units."""
    used = 0
    for i, ch in enumerate(s):
        units = 2 if ord(ch) > 0xFFFF else 1
        if used + units > limit:
            return {"text": s[:i] + TRUNCATION_MARKER, "truncated": True}
        used += units
    return {"text": s, "truncated": False}


def diagnostic(kind: str, message: Any, suggestions: list[str] | None = None, expected: str | None = None) -> dict:
    if kind not in DIAGNOSTIC_KINDS:
        raise ValueError(f"unknown diagnostic kind: {kind}")
    return {
        "ok": False,
        "kind": kind,
        "message": truncate(str(message), MESSAGE_MAX)["text"],
        "suggestions": suggestions or [],
        "expected": expected,
    }


def _first(errs: list[dict]) -> str:
    return f"{errs[0]['path']}: {errs[0]['message']}"


class Session:
    def __init__(self, inv: Inventory, max_tool_calls: int, fail_fast_after: int = 2):
        if not isinstance(max_tool_calls, int) or isinstance(max_tool_calls, bool) or max_tool_calls < 0:
            raise ValueError("max_tool_calls must be a non-negative integer")
        self.inv = inv
        self.max = max_tool_calls
        self.fail_fast_after = fail_fast_after
        self.calls = 0
        self.failures: list[dict] = []  # every failed nested call, even when the script swallowed it

    def _fail(self, name: Any, d: dict) -> dict:
        self.failures.append({"id": str(name), "diagnostic": d})
        return d

    def _spend(self, name: Any) -> dict | None:
        if self.calls >= self.max:
            return self._fail(name, diagnostic("ToolCallLimitExceeded", f"call limit {self.max} reached"))
        self.calls += 1
        return None

    def _unknown(self, name: Any, suggestions: list[str]) -> dict:
        import json

        return diagnostic("UnknownTool", f"unknown tool {json.dumps(str(name), ensure_ascii=False)}", suggestions)

    def search(self, query: str) -> dict:
        return self._spend(query) or {"ok": True, "ids": search(self.inv, query)}

    def describe(self, name: str) -> dict:
        refused = self._spend(name)
        if refused:
            return refused
        r = resolve(self.inv, name)
        if not r["ok"]:
            return self._fail(name, self._unknown(name, r["suggestions"]))
        c = r["contract"]
        return {"ok": True, "id": c["id"], "readOnly": c["readOnly"], "signature": signature(c)}

    def call(self, name: str, args: Any, invoke: Callable[[str, Any], Any]) -> dict:
        """`invoke(id, payload)` returns the tool value or raises."""
        r = resolve(self.inv, name)
        if not r["ok"]:
            return self._fail(name, self._unknown(name, r["suggestions"]))
        c = r["contract"]
        errs = validate_input(c, args)
        if errs:
            hints = [h for e in errs if "unexpected" in e for h in suggest_names(e["declared"], e["unexpected"])]
            return self._fail(name, diagnostic("InvalidToolInput", _first(errs), list(dict.fromkeys(hints)), signature(c)))
        limited = self._spend(name)
        if limited:
            return limited
        try:
            value = invoke(c["id"], wrap_input(c, args))
        except Exception as e:  # the tool boundary: anything it raises becomes a ToolFailure
            return self._fail(name, diagnostic("ToolFailure", e, [], signature(c)))
        out_errs = validate_output(c, value)
        if out_errs:
            return self._fail(name, diagnostic("InvalidToolOutput", _first(out_errs), [], signature(c)))
        return {"ok": True, "value": value}

    def batch(self, items: list[dict], invoke: Callable[[str, Any], Any]) -> dict:
        """Sequential. Stops once `fail_fast_after` consecutive failures share a kind;
        `failFast.first` is the first of those failures, untouched."""
        results: list[dict] = []
        streak = 0
        kind = None
        head = None
        fail_fast = None
        for i, item in enumerate(items):
            r = self.call(item["name"], item.get("args", MISSING), invoke)
            results.append(r)
            if r["ok"]:
                streak, kind = 0, None
                continue
            if r["kind"] == kind:
                streak += 1
            else:
                kind, streak, head = r["kind"], 1, r
            if streak >= self.fail_fast_after:
                fail_fast = {"kind": kind, "after": i, "first": head}
                break
        return {
            "ok": fail_fast is None and all(r["ok"] for r in results),
            "results": results,
            "skipped": len(items) - len(results),
            "failFast": fail_fast,
        }
