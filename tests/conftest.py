"""Fixtures. `stock_ctx` is the real PluginContext of an installed Hermes when importable.

Set HERMES_OPENCODE_REQUIRE_STOCK=1 (CI does) to fail instead of falling back to a
stand-in that has the same register surface and no nested-dispatch seam.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE_SIDECAR = Path(__file__).with_name("fake_sidecar.py")


class _StandInCtx:
    """Mirrors stock PluginContext: register_tool and dispatch_tool exist, nested_dispatch does not."""

    def __init__(self):
        self.tools = {}
        self.dispatch_tool_calls = []

    def register_tool(self, name, toolset, schema, handler, **kw):
        self.tools[name] = handler

    def dispatch_tool(self, tool_name, args, **kw):
        self.dispatch_tool_calls.append((tool_name, args))
        return "{}"


@pytest.fixture
def stock_ctx(monkeypatch):
    try:
        from hermes_cli.plugins import PluginManager
        from hermes_cli.plugins_context import PluginContext
        from hermes_cli.plugins_manifest import PluginManifest
    except Exception:
        if os.environ.get("HERMES_OPENCODE_REQUIRE_STOCK"):
            raise
        return _StandInCtx()
    ctx = PluginContext(PluginManifest(name="hermes-opencode"), PluginManager())
    assert getattr(ctx, "nested_dispatch", None) is None, "this Hermes has a seam; stock tests do not apply"
    return ctx


@pytest.fixture
def fake_sidecar_cmd():
    return [sys.executable, str(FAKE_SIDECAR)]


@pytest.fixture
def node_ok():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    out = subprocess.run([node, "--version"], capture_output=True, text=True).stdout.strip()
    if int(out.lstrip("v").split(".")[0]) < 24:
        pytest.skip("node >=24 required")
    return node
