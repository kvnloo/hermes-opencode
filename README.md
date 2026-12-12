# hermes-opencode

Hermes plugin: opencode-style Code Mode. The model writes one short script in
[psychoscript](https://www.npmjs.com/package/psychoscript), a confined JavaScript interpreter, and the script calls
Hermes tools with `await hermes.call(name, args)`. The script has no network, file, process or timer access.
Tool permissions still apply inside the script.

## Status: disabled on stock Hermes

`code_mode` needs a host seam that runs a nested call through the same turn executor as a direct call, so guardrails
and approvals apply to it. Stock Hermes has no such seam. On stock Hermes this plugin:

- registers zero tools,
- starts no process (no Node),
- logs one line: `hermes-opencode: code_mode disabled — this Hermes has no turn-scoped nested dispatch (see README)`.

It never falls back to `ctx.dispatch_tool` or registry dispatch. Those skip per-turn guardrails and approvals, so a
fallback would let a script do what the model could not do directly.

The seam is probed, not version-sniffed: the plugin registers `code_mode` only if `ctx.nested_dispatch(name, args)`
exists. Until a Hermes build provides it, `tests/test_stock_hermes.py::test_parity_with_seam` is `xfail(strict=True)`.
When a seam lands that test passes, strict mode fails CI, and the marker has to go.

## Install

```bash
hermes plugins install kvnloo/hermes-opencode
hermes plugins enable hermes-opencode
```

The plugin is off until you enable it. With the seam present, also run `npm ci --prefix <plugin dir>/sidecar`
(Node >= 24).

## Limits

50 nested calls, 30 s wall time, 256 KB of sidecar output per script.

## If a script fails

v1 keeps no durable record of nested effects. If a script crashes or times out, the nested call it last started may
or may not have run. That is the same as `execute_code` today. Every error names the last nested call started.

## Layout

| Path | What |
|---|---|
| `plugin.yaml`, `__init__.py` | Hermes plugin entry; re-exports `hermes_opencode.register` |
| `hermes_opencode/` | `register(ctx)` with the seam probe; `bridge.py` is the stdio JSON-lines host with limits |
| `sidecar/` | Node >= 24 runner; `psychoscript` pinned exactly at 0.3.0 |
| `hermes_opencode/{schema,catalog,recovery}.py`, `sidecar/lib/*.mjs` | Pure contract object, 3-state JSON Schema to TS renderer, search/describe, namespaces-only prompt, recovery protocol. Same logic in Python (host) and JS (guest), pinned by `fixtures/*.json` |
| `docs/DESIGN.md` | Design and the later list |
| `scripts/no_core_leak.sh` | Installs into a Hermes checkout and checks core is untouched |

## Develop

```bash
npm ci --prefix sidecar && node --test "sidecar/test/*.test.mjs"
uv run --with pytest python -m pytest
```

Tests that need a real Hermes `PluginContext` use one when `hermes_cli` is importable. Set
`HERMES_OPENCODE_REQUIRE_STOCK=1` to fail rather than fall back to a stand-in.

## License

MIT
