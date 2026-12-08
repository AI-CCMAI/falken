"""Falken — reference implementation of the agent-native application profile.

- `falken.app`: helper to write a Falken application (an MCP server over stdio).
- `falken.host`: the operating system's side, which starts the applications, applies
  permissions and confirmations by risk, verifies, audits, undoes and shows views.
- `falken.view`: the host's window for views, drawn in a terminal.
- `falken.draw`, `falken.pdf`, `falken.ttf`: the office's own drawing (charts, slides, PDF) in SVG, PNG and PDF.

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
# true: the risk of each call is the one its preview gives ({"risk": ...}), never below the declared one (the
# browser's press: a plain button modifies, a form sends, a payment spends). The host always asks for the preview first.
META_RISK_BY_PREVIEW = "falken/risk_by_preview"
# true: the capability opens a web address; its preview gives {"url", "search", "same_site"} without opening it, so the
# operating system can apply its own rule to an address the person did not type before anything leaves
META_ADDRESS = "falken/address"

# Risk categories (proposed for v0.1, to be validated with the applications).
RISKS = ("read", "create", "modify", "delete", "send", "spend")
