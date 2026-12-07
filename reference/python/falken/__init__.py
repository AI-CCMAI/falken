"""Falken — reference implementation of the agent-native application profile.

- `falken.app`: helper to write a Falken application (an MCP server over stdio).
- `falken.host`: the operating system's side, which starts the applications, applies
  permissions and confirmations by risk, verifies, audits, undoes and shows views.
- `falken.view`: the host's window for views, drawn in a terminal.

Nothing outside Python's standard library, so that it fits in a Buildroot image.
"""

__version__ = "0.0.2"

# Falken's keys inside MCP's `_meta`. The `falken/` prefix marks the extension; MCP
# reserves only the modelcontextprotocol.io prefixes.
META_RISK = "falken/risk"
META_POSTCONDITION = "falken/postcondition"
META_NETWORK = "falken/network"
META_PREVIEW = "falken/preview"
META_SECRETS = "falken/secrets"
META_DRY_RUN = "falken/dry_run"
META_VIEW = "falken/view"      # the capability's result carries something for the user to look at
META_LISTED = "falken/listed"  # false: it can be called, but the host does not offer it to the agent
META_CONFIRM = "falken/confirm"  # true: the user is asked whatever the risk is
META_UNDO = "falken/undo"  # true: every successful answer carries an undo

# Risk categories (proposed for v0.1, to be validated with the applications).
RISKS = ("read", "create", "modify", "delete", "send", "spend")
