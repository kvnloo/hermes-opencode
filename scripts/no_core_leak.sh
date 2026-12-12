#!/usr/bin/env bash
# Install this plugin into a stock Hermes checkout and prove nothing leaked into core.
# usage: scripts/no_core_leak.sh <path-to-hermes-agent-checkout>
#
# Baseline first: stock core already contains "code_mode" inside names such as
# `_drop_delisted_opencode_models`, so "no hits" is the wrong assertion. The checks are
# that the hit list and the package.json list are identical before and after install,
# and that the two plugin-specific names never appear in core at all.
set -euo pipefail

core="$(cd "${1:?path to a NousResearch/hermes-agent checkout}" && pwd)"
plugin="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
home="$work/home"

hits() { (cd "$core" && rg -n 'psychoscript|code_mode|hermes_opencode' agent tools hermes_cli gateway | sort || true); }
pkgs() { (cd "$core" && find . -name package.json -not -path '*/node_modules/*' -not -path './.git/*' | sort); }
dirty() { git -C "$core" status --porcelain --ignored; }

test -z "$(dirty)" || { echo "FAIL: checkout not clean before install"; exit 1; }
hits > "$work/hits.before"
pkgs > "$work/pkgs.before"
if (cd "$core" && rg -l 'psychoscript|hermes_opencode' agent tools hermes_cli gateway); then
  echo "FAIL: stock core already names the plugin"; exit 1
fi

# Same layout `hermes plugins install` produces: <HERMES_HOME>/plugins/<name>/
mkdir -p "$home/plugins/hermes-opencode"
tar -C "$plugin" --exclude=.git --exclude=node_modules --exclude=__pycache__ -cf - . | tar -C "$home/plugins/hermes-opencode" -xf -

# Load it through the real plugin classes, as a session would.
PYTHONDONTWRITEBYTECODE=1 HERMES_HOME="$home" PYTHONPATH="$core" PLUGIN_DIR="$home/plugins/hermes-opencode" python3 "$plugin/scripts/load_on_stock.py"

test -z "$(dirty)" || { echo "FAIL: install dirtied the checkout:"; dirty; exit 1; }
hits > "$work/hits.after"
pkgs > "$work/pkgs.after"
diff "$work/hits.before" "$work/hits.after" || { echo "FAIL: core hit list changed"; exit 1; }
diff "$work/pkgs.before" "$work/pkgs.after" || { echo "FAIL: package.json list changed"; exit 1; }
echo "OK: no core leak ($(wc -l < "$work/hits.before") baseline hits unchanged)"
