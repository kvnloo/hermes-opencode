import json

import pytest

import hermes_opencode


class SeamCtx:
    """A host that has a nested-dispatch seam enforcing a deny list."""

    def __init__(self):
        self.tools = {}
        self.nested = []
        self.dispatch_tool_calls = []

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools[name] = handler

    def nested_dispatch(self, name, args):
        self.nested.append(name)
        if name == "denied_tool":
            raise PermissionError("denied by guardrail")
        return json.dumps({"tool": name, "args": args})

    def dispatch_tool(self, *a, **k):
        self.dispatch_tool_calls.append(a)


def test_seam_registers_code_mode_and_denial_reaches_script(node_ok):
    ctx = SeamCtx()
    hermes_opencode.register(ctx)
    run = ctx.tools["code_mode"]
    out = json.loads(
        run(
            {
                "code": """
                const ok = await hermes.call("allowed_tool", {a: 1})
                let denied
                try { await hermes.call("denied_tool", {}) } catch (e) { denied = String(e.message) }
                return {ok, denied}
                """
            }
        )
    )
    assert out["ok"] is True
    assert out["value"]["ok"] == {"tool": "allowed_tool", "args": {"a": 1}}
    assert "denied by guardrail" in out["value"]["denied"]
    assert ctx.nested == ["allowed_tool", "denied_tool"]
    assert ctx.dispatch_tool_calls == []
