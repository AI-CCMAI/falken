"""Respuesta corta y estable de una capacidad (principio 7).

Es el mismo contrato que la CLI `aios --json` ({ok, code, data, hint, confirm}),
con dos campos de Falken:
- `say`: lo esencial de la respuesta en una frase, para decirla por voz (principio 9).
- `undo`: llamada que deshace la acción, si existe; el anfitrión la guarda en el registro.
"""


class Result:
    def __init__(self, ok=True, code="OK", data=None, hint=None, say=None, undo=None):
        self.confirm = None   # token, cuando la acción espera el sí del usuario (lo pone el anfitrión)
        self.verified = None  # resultado de la postcondición (lo pone el anfitrión)
        self.ok = ok
        self.code = code
        self.data = data if data is not None else {}
        self.hint = hint
        self.say = say
        self.undo = undo  # {"call": "<capacidad>", "args": {...}}

    def as_dict(self):
        d = {"ok": self.ok, "code": self.code, "data": self.data, "hint": self.hint}
        if self.say:
            d["say"] = self.say
        if self.undo:
            d["undo"] = self.undo
        return d


def ok(data=None, say=None, hint=None, undo=None):
    return Result(True, "OK", data, hint, say, undo)


def fail(code, hint=None, data=None, say=None):
    return Result(False, code, data, hint, say)
