"""Hermes loads a plugin directory as a package; the code lives in hermes_opencode/."""

# pytest imports this file bare when the checkout directory is not a valid module name
if __package__:
    from .hermes_opencode import register  # noqa: F401
