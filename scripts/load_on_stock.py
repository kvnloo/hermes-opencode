"""Load the plugin at $PLUGIN_DIR against a stock Hermes on PYTHONPATH; fail if it registers a tool."""

import importlib.util
import logging
import os
import sys

logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")

from hermes_cli.plugins import PluginManager
from hermes_cli.plugins_context import PluginContext
from hermes_cli.plugins_manifest import PluginManifest
from tools.registry import registry

plugin_dir = os.environ["PLUGIN_DIR"]
spec = importlib.util.spec_from_file_location(
    "hermes_plugins_hermes_opencode", os.path.join(plugin_dir, "__init__.py"), submodule_search_locations=[plugin_dir]
)
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

before = set(registry.get_all_tool_names()) if hasattr(registry, "get_all_tool_names") else None
mod.register(PluginContext(PluginManifest(name="hermes-opencode"), PluginManager()))
assert registry.get_entry("code_mode") is None, "code_mode registered on stock Hermes"
if before is not None:
    assert set(registry.get_all_tool_names()) == before, "register() changed the tool registry"
print("loaded on stock: zero tools registered")
