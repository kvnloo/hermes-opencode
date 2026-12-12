"""Contract object, inventory, ranked search, describe and the cache-safe prompt.

Mirrors sidecar/lib/catalog.mjs; both are pinned by fixtures/*.json.

Contract: {id: "server.tool", inputSchema, outputSchema?, readOnly, wrapper?: {key, required}, freeform?}
One object drives the signature the model sees, the validation the runtime runs and the
suggestions an error returns. Nothing is computed from display strings.

wrapper: the host sends {key: args}; the guest passes only `args`, validated against
inputSchema.properties[key]. wrapper.required=False lets the guest omit `args`.
freeform: the tool takes one string.
"""

from __future__ import annotations

import re
from typing import Any

from .schema import TRUNCATED, Ctx, is_obj, node, validate

_ID_RE = re.compile(r"^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$")


class _Missing:
    def __repr__(self) -> str:
        return "MISSING"


# The guest omitted `args` (JS `undefined`). Distinct from an explicit None (JSON null).
MISSING: Any = _Missing()


class ContractError(ValueError):
    pass


def _check_contract(c: Any) -> None:
    if not is_obj(c):
        raise ContractError("contract must be an object")
    cid = c.get("id")
    if not isinstance(cid, str) or not _ID_RE.match(cid):
        raise ContractError(f'bad tool id {cid!r}: want "server.tool"')
    if not isinstance(c.get("readOnly"), bool):
        raise ContractError(f"{cid}: readOnly must be a boolean")
    if "inputSchema" not in c:
        raise ContractError(f"{cid}: inputSchema is required")
    w = c.get("wrapper")
    if "wrapper" in c and not (is_obj(w) and isinstance(w.get("key"), str) and isinstance(w.get("required"), bool)):
        raise ContractError(f"{cid}: wrapper must be {{key: string, required: boolean}}")
    if "freeform" in c and not isinstance(c["freeform"], bool):
        raise ContractError(f"{cid}: freeform must be a boolean")


class Inventory:
    """Contracts sorted by id so every byte derived from them ignores insertion order."""

    def __init__(self, contracts: list[dict]):
        by_id: dict[str, dict] = {}
        for c in contracts:
            _check_contract(c)
            if c["id"] in by_id:
                raise ContractError(f"duplicate tool id: {c['id']}")
            by_id[c["id"]] = c
        self.by_id = by_id
        self.contracts = [by_id[k] for k in sorted(by_id)]


def build_inventory(contracts: list[dict]) -> Inventory:
    return Inventory(contracts)


def input_of(c: dict) -> tuple[Any, Any]:
    """(schema, root): what the guest's `args` is checked and rendered against."""
    w = c.get("wrapper")
    if not w:
        return c["inputSchema"], c["inputSchema"]
    props = c["inputSchema"].get("properties") if is_obj(c["inputSchema"]) else None
    props = props if is_obj(props) else {}
    return props.get(w["key"]), c["inputSchema"]


def wrap_input(c: dict, args: Any) -> Any:
    w = c.get("wrapper")
    if not w:
        return args
    return {} if args is MISSING else {w["key"]: args}


def signature(c: dict, budget: dict | None = None) -> str:
    """`server.tool(args: <input>): Promise<<output>>`. Input and output share one budget."""
    ctx = Ctx(budget)
    if c.get("freeform"):
        params = "input: string"
    else:
        schema, root = input_of(c)
        ctx.root = root
        t = node(schema, ctx)[0]
        w = c.get("wrapper")
        params = "" if t == "{}" else f"args{'?' if w and not w['required'] else ''}: {t}"
    ctx.root = c.get("outputSchema")
    out = node(c["outputSchema"], ctx)[0] if "outputSchema" in c else "unknown"
    return f"{c['id']}({params}): Promise<{out}>{TRUNCATED if ctx.truncated else ''}"


def validate_input(c: dict, args: Any) -> list[dict]:
    if args is MISSING:
        w = c.get("wrapper")
        return [] if w and not w["required"] else [{"path": "$", "message": "required"}]
    if c.get("freeform"):
        return [] if isinstance(args, str) else validate({"type": "string"}, args)
    schema, root = input_of(c)
    return validate(schema, args, root)


def validate_output(c: dict, value: Any) -> list[dict]:
    return validate(c["outputSchema"], value, c["outputSchema"]) if "outputSchema" in c else []


# ---- names ----

_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_ACRONYM = re.compile(r"([A-Z]+)([A-Z][a-z])")
_SEP = re.compile(r"[^A-Za-z0-9]+")


def normalize(s: str) -> list[str]:
    """camelCase, snake_case, kebab-case, dots and slashes all become the same lowercase tokens."""
    s = _ACRONYM.sub(r"\1 \2", _CAMEL.sub(r"\1 \2", str(s)))
    return [t for t in _SEP.sub(" ", s).strip().lower().split(" ") if t]


def _lev(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        cur = [i]
        for j in range(1, len(b) + 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if a[i - 1] == b[j - 1] else 1)))
        prev = cur
    return prev[-1]


def suggest_ids(inv: Inventory, name: str, n: int = 3) -> list[str]:
    """Closest ids to a name the model typed. A bare tool name matches by its tool part,
    so an ambiguous bare name lists every server that has it."""
    q = str(name).lower()
    limit = max(2, len(q) // 3)
    scored = [(min(_lev(q, c["id"].lower()), _lev(q, c["id"].split(".")[1].lower())), c["id"]) for c in inv.contracts]
    return [i for d, i in sorted(x for x in scored if x[0] <= limit)[:n]]


def suggest_names(declared: list[str], name: str, n: int = 3) -> list[str]:
    q = str(name).lower()
    limit = max(2, len(q) // 3)
    return [k for d, k in sorted((_lev(q, k.lower()), k) for k in declared if _lev(q, k.lower()) <= limit)[:n]]


def resolve(inv: Inventory, name: str) -> dict:
    """Bare names never resolve: they would start failing the day another server adds the same tool."""
    c = inv.by_id.get(name) if isinstance(name, str) else None
    return {"ok": True, "contract": c} if c else {"ok": False, "suggestions": suggest_ids(inv, name)}


# ---- search ----


def search(inv: Inventory, query: str, limit: int = 20) -> list[str]:
    """Every query token must match an id token: exact (tool part 3, server part 2) or
    prefix (1). An exact whole-id match adds 10. Ties break by id."""
    q = normalize(query)
    if not q:
        return []
    joined = " ".join(q)
    scored = []
    for c in inv.contracts:
        server, tool = (normalize(p) for p in c["id"].split("."))
        total = 0
        for t in q:
            best = max(
                [3 if x == t else 1 if x.startswith(t) else 0 for x in tool]
                + [2 if x == t else 1 if x.startswith(t) else 0 for x in server]
                + [0]
            )
            if best == 0:
                break
            total += best
        else:
            scored.append((-(total + (10 if " ".join(normalize(c["id"])) == joined else 0)), c["id"]))
    return [i for _, i in sorted(scored)[:limit]]


# ---- prompt ----


def render_prompt(inv: Inventory) -> str:
    """Namespaces only, sorted, no counts: the bytes change only when a namespace appears,
    and a namespace never disappears when a tool is added. Empty inventory emits nothing."""
    ns = sorted({c["id"].split(".")[0] for c in inv.contracts})
    if not ns:
        return ""
    return "\n".join(
        [
            "Tool catalog: namespaces only. In the script call `search(query)` to find tools and `describe(id)` for a signature; ids look like `namespace.tool`. Both count as tool calls.",
            f"Namespaces: {', '.join(ns)}",
        ]
    )
