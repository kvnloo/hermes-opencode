import json

import pytest

from hermes_opencode import make_handler
from hermes_opencode.bridge import Bridge, Limits


def run(cmd, mode, dispatch=None, limits=Limits()):
    seen = []

    def default(name, args):
        seen.append(name)
        return {"ok": name}

    b = Bridge(cmd, dispatch or default, limits)
    return b.run(mode), seen


def test_bridge_limits_max_calls_names_last_started(fake_sidecar_cmd):
    res, seen = run(fake_sidecar_cmd, "calls:60")
    assert res["error"] == "max_calls"
    assert len(seen) == 50
    assert res["last_call"] == {"id": 50, "name": "tool_50"}
    assert "tool_50" in res["message"]


def test_bridge_limits_wall_timeout_names_last_started(fake_sidecar_cmd):
    res, _ = run(fake_sidecar_cmd, "hang", limits=Limits(wall_seconds=1.0))
    assert res["error"] == "wall_timeout"
    assert res["last_call"]["name"] == "tool_1"


def test_bridge_limits_oversize_output_names_last_started(fake_sidecar_cmd):
    res, _ = run(fake_sidecar_cmd, "big")
    assert res["error"] == "output_too_large"
    assert res["last_call"]["name"] == "tool_1"


def test_bridge_ok_path_and_dispatch_errors_reach_guest(fake_sidecar_cmd):
    res, _ = run(fake_sidecar_cmd, "echo", dispatch=lambda n, a: {"n": n})
    assert res == {"ok": True, "value": {"n": "echo_1"}, "logs": []}

    def deny(n, a):
        raise PermissionError("blocked by policy")

    res, _ = run(fake_sidecar_cmd, "echo", dispatch=deny)
    assert res["ok"] is False and "blocked by policy" in res["message"]


def test_no_leftover_process_after_limit(fake_sidecar_cmd):
    b = Bridge(fake_sidecar_cmd, lambda n, a: 1, Limits(wall_seconds=1.0))
    b.run("hang")
    assert b.proc.poll() is not None


