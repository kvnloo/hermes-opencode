"""hermes-opencode: `code_mode`, a confined psychoscript script that calls Hermes tools.

`code_mode` is registered only when the host exposes a turn-scoped nested-dispatch seam,
`ctx.nested_dispatch(name, args)`. That seam runs a nested call through the same turn
executor as a direct call, so guardrails and approvals apply inside the script. Stock
Hermes has no such seam. There the plugin registers nothing, starts no process, and logs
one line. It never falls back to `ctx.dispatch_tool` or registry dispatch, which skip
those checks.

A script that crashes or times out may have started a nested call that did or did not
finish. v1 keeps no durable record of nested effects; errors name the last call started.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path

from .bridge import Bridge, Limits

logger = logging.getLogger(__name__)

DISABLED_LINE = (
    "hermes-opencode: code_mode disabled \u2014 this Hermes has no turn-scoped nested dispatch (see README)"
)
SIDECAR_DIR = Path(__file__).resolve().parent.parent / "sidecar"
MIN_NODE_MAJOR = 24

SCHEMA = {
    "name": "code_mode",
    "description": (
        "Run one short script in a confined JavaScript interpreter. The script calls Hermes tools with "
        "`await hermes.call(name, args)` and returns a JSON value. It has no network, file, process or "
        "timer access. Tool permissions apply to every nested call exactly as for a direct call. Limits: "
        "50 nested calls, 30 s, 256 KB of output. If the script fails, the error names the last nested "
        "call started; that call may or may not have run."
    ),
    "parameters": {
        "type": "object",
        "properties": {"code": {"type": "string", "description": "Script body; use `return` for the result."}},
        "required": ["code"],
    },
}


def _has_nested_dispatch(ctx) -> bool:
    return callable(getattr(ctx, "nested_dispatch", None))


def _node() -> str | None:
    node = shutil.which("node")
    if not node:
        return None
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=10).stdout
        return node if int(out.strip().lstrip("v").split(".")[0]) >= MIN_NODE_MAJOR else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _error(error: str, message: str) -> str:
    return json.dumps({"ok": False, "error": error, "message": message})


def make_handler(ctx):
    def handler(args: dict, **_kw) -> str:
        if not _has_nested_dispatch(ctx):
            return _error("no_nested_dispatch", DISABLED_LINE)
        if not (SIDECAR_DIR / "node_modules" / "psychoscript").is_dir():
            return _error("sidecar_not_installed", f"run: npm ci --prefix {SIDECAR_DIR}")
        node = _node()
        if node is None:
            return _error("node_unavailable", f"Node >= {MIN_NODE_MAJOR} is required on PATH")
        code = (args or {}).get("code")
        if not isinstance(code, str) or not code.strip():
            return _error("bad_arguments", "`code` must be a non-empty string")
        bridge = Bridge([node, str(SIDECAR_DIR / "run.mjs")], ctx.nested_dispatch, Limits())
        return json.dumps(bridge.run(code))

    return handler


def register(ctx) -> None:
    if not _has_nested_dispatch(ctx):
        logger.info(DISABLED_LINE)
        return
    ctx.register_tool(
        name="code_mode",
        toolset="code_mode",
        schema=SCHEMA,
        handler=make_handler(ctx),
        check_fn=lambda: _node() is not None,
        description=SCHEMA["description"],
    )
