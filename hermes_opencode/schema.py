"""JSON Schema -> TypeScript renderer (three-state) and a small validator.

Mirrors sidecar/lib/schema.mjs; both are pinned by fixtures/*.json.

    known-empty    `{}`       an object schema with no members
    unrecoverable  `unknown`  missing / `true` / unresolved $ref / cycle / budget exhausted
    impossible     `never`    `false`, empty enum, intersection with `never`

Budget: one shared {work, out} per render. Every node costs 1 work; every leaf and
property key spends output chars. When either runs out, nodes degrade to `unknown` and
the result ends with ` // truncated`.
"""

from __future__ import annotations

import json
import re
from typing import Any

DEFAULT_BUDGET = {"work": 2000, "out": 4000}
TRUNCATED = " // truncated"
_IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
UNION, INTER, ATOM = 0, 1, 2


def _key(k: str) -> str:
    return k if _IDENT.match(k) else json.dumps(k, ensure_ascii=False)


def _wrap(r: tuple[str, int], minimum: int) -> str:
    return f"({r[0]})" if r[1] < minimum else r[0]


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def is_obj(x: Any) -> bool:
    return isinstance(x, dict)


def resolve_ref(ref: Any, root: Any) -> Any:
    """Resolve a same-document `#/...` pointer. None when unresolvable."""
    if not isinstance(ref, str) or not ref.startswith("#"):
        return None
    if ref == "#":
        return root
    if not ref.startswith("#/"):
        return None
    cur = root
    for raw in ref[2:].split("/"):
        k = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        elif isinstance(cur, list) and k.isdigit() and int(k) < len(cur):
            cur = cur[int(k)]
        else:
            return None
    return cur


class Ctx:
    def __init__(self, budget: dict | None = None):
        b = budget or {}
        self.root: Any = None
        self.max_work = b.get("work", DEFAULT_BUDGET["work"])
        self.max_out = b.get("out", DEFAULT_BUDGET["out"])
        self.work = 0
        self.used = 0
        self.truncated = False


def _leaf(ctx: Ctx, t: str) -> tuple[str, int]:
    ctx.used += len(t)
    return (t, ATOM)


def _degrade(ctx: Ctx) -> tuple[str, int]:
    ctx.truncated = True
    return ("unknown", ATOM)


def _union(parts: list[tuple[str, int]]) -> tuple[str, int]:
    seen: list[tuple[str, int]] = []
    for p in parts:
        if p[0] != "never" and not any(s[0] == p[0] for s in seen):
            seen.append(p)
    if any(s[0] == "unknown" for s in seen):
        return ("unknown", ATOM)
    if not seen:
        return ("never", ATOM)
    if len(seen) == 1:
        return seen[0]
    return (" | ".join(_wrap(p, INTER) for p in seen), UNION)


def _inter(parts: list[tuple[str, int]]) -> tuple[str, int]:
    if any(p[0] == "never" for p in parts):
        return ("never", ATOM)
    keep: list[tuple[str, int]] = []
    for p in parts:
        if p[0] != "unknown" and not any(k[0] == p[0] for k in keep):
            keep.append(p)
    if not keep:
        return ("unknown", ATOM)
    if len(keep) == 1:
        return keep[0]
    return (" & ".join(_wrap(p, INTER) for p in keep), INTER)


def _literal(ctx: Ctx, v: Any) -> tuple[str, int]:
    if v is None or isinstance(v, (str, bool, int, float)):
        return _leaf(ctx, _json(v))
    return ("unknown", ATOM)


def node(s: Any, ctx: Ctx, refs: tuple = ()) -> tuple[str, int]:
    ctx.work += 1
    if ctx.work > ctx.max_work or ctx.used >= ctx.max_out:
        return _degrade(ctx)
    if s is False:
        return _leaf(ctx, "never")
    if not is_obj(s):
        return _leaf(ctx, "unknown")
    if "$ref" in s:
        # Cycle key: a ref already being expanded on the current path. A sibling that
        # repeats the same ref is not on the path, so it renders normally.
        if s["$ref"] in refs:
            return _leaf(ctx, "unknown")
        target = resolve_ref(s["$ref"], ctx.root)
        if target is None:
            return _leaf(ctx, "unknown")
        rest = {k: v for k, v in s.items() if k != "$ref"}
        t = node(target, ctx, (*refs, s["$ref"]))
        return _inter([t, node(rest, ctx, refs)]) if rest else t
    parts = []
    own = _own_type(s, ctx, refs)
    if own:
        parts.append(own)
    if isinstance(s.get("allOf"), list):
        parts.extend(node(sub, ctx, refs) for sub in s["allOf"])
    for k in ("anyOf", "oneOf"):
        if isinstance(s.get(k), list):
            parts.append(_union([node(sub, ctx, refs) for sub in s[k]]))
    return _inter(parts)


def _own_type(s: dict, ctx: Ctx, refs: tuple):
    if "const" in s:
        return _literal(ctx, s["const"])
    if isinstance(s.get("enum"), list):
        return _union([_literal(ctx, v) for v in s["enum"]])
    types = s.get("type")
    if isinstance(types, str):
        types = [types]
    if not isinstance(types, list):
        if is_obj(s.get("properties")) or isinstance(s.get("required"), list) or "additionalProperties" in s:
            types = ["object"]
        elif "items" in s or isinstance(s.get("prefixItems"), list):
            types = ["array"]
        else:
            return None
    out = []
    for t in types:
        if t in ("string", "boolean", "null"):
            out.append(_leaf(ctx, t))
        elif t in ("number", "integer"):
            out.append(_leaf(ctx, "number"))
        elif t == "object":
            out.append(_object_type(s, ctx, refs))
        elif t == "array":
            out.append(_array_type(s, ctx, refs))
        else:
            out.append(_leaf(ctx, "unknown"))
    return _union(out)


def _object_type(s: dict, ctx: Ctx, refs: tuple):
    props = s["properties"] if is_obj(s.get("properties")) else {}
    req = [k for k in s["required"] if isinstance(k, str)] if isinstance(s.get("required"), list) else []
    members: list[str] = []
    overflow = False
    for k, sub in props.items():
        if ctx.used >= ctx.max_out:
            overflow = True
            break
        ctx.used += len(k)
        members.append(f"{_key(k)}{'' if k in req else '?'}: {node(sub, ctx, refs)[0]}")
    if not overflow:
        members.extend(f"{_key(k)}: unknown" for k in req if k not in props)
    ap = s.get("additionalProperties")
    if overflow:
        ctx.truncated = True
        members.append("[key: string]: unknown")
    elif ap is True:
        members.append("[key: string]: unknown")
    elif is_obj(ap):
        members.append(f"[key: string]: {node(ap, ctx, refs)[0]}")
    return (f"{{ {'; '.join(members)} }}" if members else "{}", ATOM)


def _array_type(s: dict, ctx: Ctx, refs: tuple):
    def item(x):
        return _leaf(ctx, "unknown") if x is None or x is True else node(x, ctx, refs)

    if isinstance(s.get("prefixItems"), list):
        elems = [item(x)[0] for x in s["prefixItems"]]
        if s.get("items") is False:
            return (f"[{', '.join(elems)}]", ATOM)
        elems.append(f"...{_wrap(item(s.get('items')), ATOM)}[]")
        return (f"[{', '.join(elems)}]", ATOM)
    return (f"{_wrap(item(s.get('items')), ATOM)}[]", ATOM)


def render_type(schema: Any, budget: dict | None = None, root: Any = None) -> str:
    """Render one schema document. `root` is the document `$ref`s resolve against."""
    ctx = Ctx(budget)
    ctx.root = schema if root is None else root
    return node(schema, ctx)[0] + (TRUNCATED if ctx.truncated else "")


# ---- validation ----


def _type_of(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    return "array" if isinstance(v, list) else "object"


def _matches(t: str, v: Any) -> bool:
    if t == "integer":
        return not isinstance(v, bool) and (isinstance(v, int) or (isinstance(v, float) and v.is_integer()))
    return _type_of(v) == t


def _equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    return a == b and (type(a) is type(b) or {type(a), type(b)} <= {int, float})


def validate(schema: Any, value: Any, root: Any = None) -> list[dict]:
    """Returns [{path, message, unexpected?, declared?}]; empty means valid."""
    errs: list[dict] = []
    _check(schema, value, "$", schema if root is None else root, 0, errs)
    return errs


def _check(s: Any, v: Any, p: str, root: Any, hops: int, errs: list) -> None:
    if s is False:
        errs.append({"path": p, "message": "not allowed"})
        return
    if not is_obj(s):
        return
    if "$ref" in s and hops < 32:
        t = resolve_ref(s["$ref"], root)
        if t is not None:
            _check(t, v, p, root, hops + 1, errs)

    def ok(sub) -> bool:
        e: list = []
        _check(sub, v, p, root, hops, e)
        return not e

    if isinstance(s.get("allOf"), list):
        for sub in s["allOf"]:
            _check(sub, v, p, root, hops, errs)
    if isinstance(s.get("anyOf"), list) and not any(ok(sub) for sub in s["anyOf"]):
        errs.append({"path": p, "message": "does not match any allowed shape"})
    if isinstance(s.get("oneOf"), list):
        n = sum(1 for sub in s["oneOf"] if ok(sub))
        if n != 1:
            errs.append({"path": p, "message": "does not match any allowed shape" if n == 0 else "matches more than one shape"})
    if "const" in s and not _equal(s["const"], v):
        errs.append({"path": p, "message": f"must equal {_json(s['const'])}"})
    if isinstance(s.get("enum"), list) and not any(_equal(e, v) for e in s["enum"]):
        errs.append({"path": p, "message": f"must be one of {', '.join(_json(e) for e in s['enum'])}"})
    types = [s["type"]] if isinstance(s.get("type"), str) else s.get("type")
    if isinstance(types, list) and not any(_matches(t, v) for t in types):
        errs.append({"path": p, "message": f"expected {' | '.join(types)}, got {_type_of(v)}"})
        return
    if isinstance(v, dict):
        props = s["properties"] if is_obj(s.get("properties")) else {}
        if isinstance(s.get("required"), list):
            errs.extend({"path": f"{p}.{k}", "message": "required"} for k in s["required"] if k not in v)
        for k, x in v.items():
            if k in props:
                _check(props[k], x, f"{p}.{k}", root, hops, errs)
            elif s.get("additionalProperties") is False:
                errs.append({"path": f"{p}.{k}", "message": "unexpected property", "unexpected": k, "declared": list(props)})
            elif is_obj(s.get("additionalProperties")):
                _check(s["additionalProperties"], x, f"{p}.{k}", root, hops, errs)
    elif isinstance(v, list):
        pre = s["prefixItems"] if isinstance(s.get("prefixItems"), list) else []
        for i, x in enumerate(v):
            if i < len(pre):
                _check(pre[i], x, f"{p}[{i}]", root, hops, errs)
            elif "items" in s and not isinstance(s["items"], list):
                _check(s["items"], x, f"{p}[{i}]", root, hops, errs)
