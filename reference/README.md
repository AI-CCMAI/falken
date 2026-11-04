# Implementación de referencia (Python)

Código para escribir aplicaciones Falken y para el anfitrión que las usa en nombre del agente. Solo biblioteca estándar de Python, para que quepa en la imagen de Buildroot de OSYR. Licencia MIT ([LICENSE-CODE](../LICENSE-CODE)).

```
reference/python/falken/
  app.py      ayudante para escribir una aplicación (servidor MCP por stdio)
  host.py     anfitrión: permisos por riesgo, confirmación, verificación, auditoría
  mcp.py      JSON-RPC por stdio, escrito a mano (sin el SDK de MCP)
  result.py   respuesta corta: el contrato de `osyr --json` + say + undo
apps/
  notes.json            manifiesto: nombre y orden para arrancar la aplicación
  notes/notes_app.py    Notas: ficheros Markdown en ~/Notes
bin/falken-host         lanzador desde el repositorio
tests/                  pruebas de extremo a extremo por MCP real
```

```sh
bin/falken-host caps notes
bin/falken-host call notes.create --args '{"title": "Compra", "body": "- pan"}' --request "apunta comprar pan"
bin/falken-host call notes.delete --args '{"id": "compra"}'                 # → CONFIRM_REQUIRED + token
bin/falken-host call notes.delete --args '{"id": "compra"}' --confirm TOKEN # tras el sí del usuario
bin/falken-host log
python3 -m unittest discover -s tests
```

## Decisiones (propuestas para la v0.1)

**Una aplicación es un servidor MCP normal.** Cada capacidad es una herramienta MCP con sus anotaciones estándar (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`), derivadas del riesgo. Lo que añade Falken va en `_meta` con el prefijo `falken/`:

| Clave | Qué es |
| --- | --- |
| `falken/risk` | `read`, `create`, `modify`, `delete`, `send` o `spend` |
| `falken/postcondition` | cómo comprobar que la acción funcionó (ver abajo) |
| `falken/preview` | la capacidad sabe describir lo que haría sin hacerlo |
| `falken/network` | necesita red o saca datos del equipo |
| `falken/secrets` | parámetros que nunca se escriben en el registro |

**La seguridad la pone el anfitrión, no la aplicación ni el modelo.** El anfitrión pide confirmación para `delete`, `send`, `spend` y para cualquier capacidad sin riesgo declarado. Antes de pedirla, llama a la capacidad con `_meta["falken/dry_run"]` para obtener una vista previa ("Move the note 'Compra' to the trash"). El token es de un solo uso, caduca a los 5 minutos y solo vale para esa capacidad con esos mismos argumentos. Es la misma convención que ya usa `osyr update` (`CONFIRM_REQUIRED` + `confirm`).

**Postcondiciones que comprueba un programa** (pregunta abierta del manifiesto). Una postcondición es una llamada a una capacidad de lectura y el resultado que se espera de ella:

```json
{"call": "get", "args": {"id": "$args.id"}, "expect": {"code": "NOT_FOUND"}}
{"call": "get", "args": {"id": "$args.id"},
 "expect": {"ok": true, "data": {"body": {"$contains": "$args.text"}}}}
```

`$args.x` y `$result.data.x` se sustituyen por sus valores; `expect` se compara por coincidencia parcial. El anfitrión solo acepta comprobaciones con capacidades `read`. Si la aplicación dice que todo fue bien pero la comprobación falla, la respuesta pasa a `NOT_VERIFIED`. Las mismas postcondiciones sirven después para el validador y las pruebas de conformidad.

**Deshacer.** Una capacidad puede devolver `undo: {call, args}`, que el anfitrión guarda en el registro. En Notas, borrar mueve la nota a `.trash` y se deshace con `restore`.

**Registro de auditoría.** Va en `~/.local/share/falken/audit.jsonl`, una línea JSON por evento, y `falken-host log` lo muestra en lenguaje claro. Guarda la petición del usuario, la capacidad, el riesgo, los argumentos (sin secretos), si se confirmó, el resultado, la verificación y cómo deshacer.

## Lo aprendido con Notas

- Las anotaciones de MCP no bastan para separar `modify` de `delete`: las dos son `destructiveHint`. Por eso hace falta `falken/risk`.
- `modify` no pide confirmación, pero `update` sobrescribe el texto entero y no tiene `undo`. Hay dos opciones: guardar versiones para poder deshacer, o pedir confirmación cuando una acción `modify` no ofrece `undo`. **Pendiente de decidir.**
- El identificador es el nombre del fichero. Así las notas creadas a mano también aparecen, pero el identificador cambia si el usuario renombra el fichero.
- `say` y `hint` en inglés, como en la CLI `osyr`. Queda por decidir cómo se localiza lo que se dice por voz (principio 9).

## Pendiente

- Que el agente no pueda modificar el registro: lo tiene que garantizar el sistema operativo (otro usuario, o `chattr +a`). Hoy el registro lo escribe el usuario.
- Exportar el registro a OCSF y OpenTelemetry.
- Pedir permiso la primera vez que se usa una capacidad con `falken/network`.
- Vistas bajo demanda (MCP Apps) y la equivalencia vista ↔ capacidad.
- Conexión con OSYR: copiar la biblioteca y las aplicaciones en la imagen y exponer el anfitrión en la CLI (`osyr app call …`, o un espacio nuevo, porque `osyr app` ya lanza aplicaciones gráficas).
