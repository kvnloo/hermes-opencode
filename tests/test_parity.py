"""Host half of the host/guest parity suite (L2P-D7).

sidecar/test/parity.test.mjs runs the same fixtures through the Node guest. A fixture edit
that only one side honours fails that side. Test names carry the T-L2P-nn ids.
"""

import json
import random
from pathlib import Path

import pytest

from hermes_opencode.catalog import (
    MISSING,
    ContractError,
    build_inventory,
    input_of,
    normalize,
    render_prompt,
    search,
    signature,
    validate_input,
    wrap_input,
)
from hermes_opencode.recovery import DIAGNOSTIC_KINDS, Session, truncate
from hermes_opencode.schema import render_type, validate

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def fx(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


RENDER, VERDICTS, CATALOG, RECOVERY = fx("render"), fx("validate"), fx("catalog"), fx("recovery")
INV = build_inventory(CATALOG["contracts"])
RINV = build_inventory(RECOVERY["contracts"])


def lines(errs):
    return [f"{e['path']}: {e['message']}" for e in errs]


def args_of(f):
    return MISSING if f.get("omitted") else f["args"]


@pytest.mark.parametrize("f", RENDER, ids=lambda f: f["name"])
def test_render(f):
    assert render_type(f["schema"], f.get("budget")) == f["ts"]


@pytest.mark.parametrize("f", VERDICTS, ids=lambda f: f["name"])
def test_validate(f):
    assert lines(validate(f["schema"], f["value"])) == f["errors"]


def test_T_L2P_02_allof_required_param_is_rendered_never_zero_arg():
    assert signature(INV.by_id["x.find"]) == CATALOG["signatures"]["x.find"]


def test_T_L2P_03_signatures_match_fixtures_and_each_document_keeps_its_ref_namespace():
    for cid, sig in CATALOG["signatures"].items():
        assert signature(INV.by_id[cid]) == sig, cid


def test_T_L2P_11_wrapper_optionality_is_preserved():
    assert "(args?: " in signature(INV.by_id["web.fetch-page"])
    assert "(args: " in signature(INV.by_id["web.search"])


def test_wrapper_and_omitted_args_build_the_host_payload():
    for w in CATALOG["wrapped_payloads"]:
        assert wrap_input(INV.by_id[w["id"]], args_of(w)) == w["payload"]


def test_input_verdicts_follow_the_contract():
    for v in CATALOG["input_verdicts"]:
        assert lines(validate_input(INV.by_id[v["id"]], args_of(v))) == v["errors"], v["id"]


def test_input_of_resolves_the_wrapped_property_against_the_input_document():
    assert input_of(INV.by_id["web.search"])[0]["required"] == ["q"]


def test_signature_budget_is_shared_across_input_and_output():
    big = {"type": "object", "properties": {k: {"type": "string"} for k in "abcd"}}
    sig = signature({"id": "m.big", "inputSchema": big, "outputSchema": big, "readOnly": True}, {"out": 10})
    assert sig.endswith("// truncated"), sig


def test_T_L2P_04_catalog_bytes_do_not_depend_on_insertion_order():
    def bytes_of(i):
        return render_prompt(i), "\n".join(signature(c) for c in i.contracts)

    want = bytes_of(INV)
    for seed in range(1, 6):
        xs = list(CATALOG["contracts"])
        random.Random(seed).shuffle(xs)
        assert bytes_of(build_inventory(xs)) == want
    assert [c["id"] for c in INV.contracts] == CATALOG["ids_sorted"]


def test_T_L2P_05_empty_inventory_emits_zero_bytes():
    assert render_prompt(build_inventory([])) == ""


def test_prompt_is_the_fixture_bytes():
    assert render_prompt(INV) == CATALOG["prompt"]


def test_T_L2P_06_adding_a_tool_never_hides_a_visible_namespace():
    def visible(i):
        parts = render_prompt(i).split("\nNamespaces: ")
        return set(parts[1].split(", ")) if len(parts) > 1 else set()

    xs = list(CATALOG["contracts"])
    random.Random(7).shuffle(xs)
    cur, prev = [], set()
    for c in xs:
        cur.append(c)
        nxt = visible(build_inventory(cur))
        assert prev <= nxt, f"namespace vanished after adding {c['id']}"
        prev = nxt


def test_T_L2P_09_duplicate_ids_are_a_build_error():
    c = CATALOG["contracts"][0]
    with pytest.raises(ContractError):
        build_inventory([c, dict(c)])


def test_bad_contracts_are_rejected_at_the_boundary():
    ok = {"id": "a.b", "inputSchema": {}, "readOnly": True}
    for bad in [{**ok, "id": "bare"}, {**ok, "readOnly": "yes"}, {"id": "a.b", "readOnly": True}, {**ok, "wrapper": {"key": "k"}}]:
        with pytest.raises(ContractError):
            build_inventory([bad])


def test_T_L2P_12_search_treats_camel_snake_kebab_and_dots_the_same():
    for s in CATALOG["searches"]:
        assert search(INV, s["q"]) == s["ids"], s["q"]
    for n in CATALOG["normalize"]:
        assert normalize(n["in"]) == n["out"], n["in"]


# ---- recovery ----


def replier(replies):
    queue = list(replies)
    state = {"n": 0}

    def invoke(_id, _payload):
        state["n"] += 1
        if not queue:
            raise AssertionError("fixture ran out of replies")
        r = queue.pop(0)
        if "error" in r:
            raise RuntimeError(r["error"])
        return r["value"]

    return invoke, state


def test_diagnostic_kinds_are_the_closed_set():
    assert list(DIAGNOSTIC_KINDS) == RECOVERY["diagnostic_kinds"]


@pytest.mark.parametrize("f", RECOVERY["calls"], ids=lambda f: f["name"])
def test_call(f):
    s = Session(RINV, max_tool_calls=50)
    invoke, state = replier(f["replies"])
    assert s.call(f["id"], f["args"], invoke) == f["expect"]
    assert state["n"] == f["dispatched"]
    assert len(s.failures) == (0 if f["expect"]["ok"] else 1)


@pytest.mark.parametrize("f", RECOVERY["batches"], ids=lambda f: f["name"])
def test_batch(f):
    s = Session(RINV, max_tool_calls=50)
    invoke, state = replier(f["replies"])
    r = s.batch(f["items"], invoke)
    assert ["ok" if x["ok"] else x["kind"] for x in r["results"]] == f["kinds"]
    assert r["skipped"] == f["skipped"]
    assert state["n"] == f["dispatched"]
    assert r["failFast"] == f["failFast"]
    assert len(s.failures) == sum(1 for x in r["results"] if not x["ok"])


def test_discovery_calls_are_counted_against_max_tool_calls():
    s = Session(RINV, max_tool_calls=RECOVERY["budget"]["max"])
    kinds = []
    for op, arg in RECOVERY["budget"]["ops"]:
        r = getattr(s, op)(arg)
        kinds.append("ok" if r["ok"] else r["kind"])
    assert kinds == RECOVERY["budget"]["kinds"]


def test_describe_returns_the_signature_the_validator_uses():
    s = Session(RINV, max_tool_calls=5)
    assert s.describe("fs.readFile")["signature"] == signature(RINV.by_id["fs.readFile"])


@pytest.mark.parametrize("f", RECOVERY["truncate"], ids=lambda f: f"{f['s']!r}-{f['max']}")
def test_T_L2P_13_truncation_is_surrogate_safe(f):
    assert truncate(f["s"], f["max"]) == {"text": f["text"], "truncated": f["truncated"]}
