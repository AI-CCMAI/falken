"""Falken — implementación de referencia del perfil de aplicaciones nativas de agente.

- `falken.app`: ayudante para escribir una aplicación Falken (un servidor MCP por stdio).
- `falken.host`: el anfitrión del sistema operativo, que arranca las aplicaciones,
  aplica permisos y confirmaciones según el riesgo, verifica y audita.

Sin dependencias fuera de la biblioteca estándar de Python, para que quepa en
una imagen de Buildroot.
"""

__version__ = "0.0.1"

# Claves de Falken dentro de `_meta` de MCP. El prefijo `falken/` marca la
# extensión; MCP reserva solo los prefijos de modelcontextprotocol.io.
META_RISK = "falken/risk"
META_POSTCONDITION = "falken/postcondition"
META_NETWORK = "falken/network"
META_PREVIEW = "falken/preview"
META_SECRETS = "falken/secrets"
META_DRY_RUN = "falken/dry_run"

# Categorías de riesgo (propuesta para la v0.1, a validar con las aplicaciones).
RISKS = ("read", "create", "modify", "delete", "send", "spend")
