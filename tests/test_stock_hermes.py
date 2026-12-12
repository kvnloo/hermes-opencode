import json
import logging
import subprocess

import pytest

import hermes_opencode
from hermes_opencode import DISABLED_LINE


def test_stock_hermes_registers_nothing(stock_ctx, caplog):
    registered = []
    real = stock_ctx.register_tool
    stock_ctx.register_tool = lambda *a, **k: registered.append((a, k)) or real(*a, **k)
    with caplog.at_level(logging.DEBUG, logger="hermes_opencode"):
        hermes_opencode.register(stock_ctx)
    assert registered == []
    assert [r.getMessage() for r in caplog.records if r.name.startswith("hermes_opencode")] == [DISABLED_LINE]
    assert DISABLED_LINE == (
        "hermes-opencode: code_mode disabled \u2014 this Hermes has no turn-scoped nested dispatch (see README)"
    )


def test_never_falls_back_to_registry_dispatch(stock_ctx, monkeypatch):
    dispatched = []
    monkeypatch.setattr(stock_ctx, "dispatch_tool", lambda *a, **k: dispatched.append(a) or "{}", raising=False)
    try:
        import tools.registry as reg

        monkeypatch.setattr(reg.registry, "dispatch", lambda *a, **k: dispatched.append(a) or "{}")
    except ImportError:
        pass
    hermes_opencode.register(stock_ctx)
    # force the handler as if code_mode were registered anyway
    handler = hermes_opencode.make_handler(stock_ctx)
    out = json.loads(handler({"code": 'return await hermes.call("terminal", {})'}))
    assert out["error"] == "no_nested_dispatch"
    assert dispatched == []


def test_no_node_on_stock(stock_ctx, monkeypatch):
    spawned = []
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawned.append(a) or pytest.fail("Popen called"))
    hermes_opencode.register(stock_ctx)
    hermes_opencode.make_handler(stock_ctx)({"code": "return 1"})
    assert spawned == []


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="needs a host turn-scoped nested-dispatch seam")
def test_parity_with_seam(stock_ctx):
    """Same call denied directly <=> denied nested, allowed <=> allowed, through the host's own seam.

    On a Hermes with the seam this runs the plugin against it; on stock Hermes `code_mode`
    is not registered, so the test fails and xfail(strict) holds. When a seam lands the
    test passes, strict turns that into a CI failure, and the marker must be removed.
    """
    registered = {}
    real = stock_ctx.register_tool
    stock_ctx.register_tool = lambda name, *a, **k: registered.setdefault(name, a) and real(name, *a, **k)
    hermes_opencode.register(stock_ctx)
    assert "code_mode" in registered
    seam = stock_ctx.nested_dispatch
    for name, args in [("allowed_tool", {}), ("denied_tool", {})]:
        direct = _outcome(lambda: stock_ctx.dispatch_tool(name, args))
        nested = _outcome(lambda: seam(name, args))
        assert direct == nested


def _outcome(fn):
    try:
        return ("ok", fn())
    except Exception as e:  # a denial is any refusal the host raises
        return ("denied", type(e).__name__)
