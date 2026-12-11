"""Short, stable answer of a capability (principle 7).

The same contract as the `osyr --json` command line ({ok, code, data, hint, confirm}),
with three fields of Falken's:
- `say`: the gist of the answer in one sentence, to be spoken (principle 9).
- `undo`: the call that takes the action back, if there is one; the host keeps it in the log.
- `view`: something for the user to look at (principle 8). The host draws it in a window
  and keeps it out of what the agent reads; `data` holds the short version for the agent.
"""


class Result:
    def __init__(self, ok=True, code="OK", data=None, hint=None, say=None, undo=None, view=None):
        self.confirm = None   # token, when the action waits for the user's yes (set by the host)
        self.verified = None  # outcome of the postcondition (set by the host)
        self.unconfirmed = False  # done, but its check could not be completed (set by the host): not to be repeated
        self.ok = ok
        self.code = code
        self.data = data if data is not None else {}
        self.hint = hint
        self.say = say
        self.undo = undo  # {"call": "<capability>", "args": {...}}
        self.view = view  # {"kind": "document" | "list", ...}

    def as_dict(self):
        d = {"ok": self.ok, "code": self.code, "data": self.data, "hint": self.hint}
        for key in ("say", "undo", "view"):
            if getattr(self, key):
                d[key] = getattr(self, key)
        return d


def ok(data=None, say=None, hint=None, undo=None, view=None):
    return Result(True, "OK", data, hint, say, undo, view)


def fail(code, hint=None, data=None, say=None):
    return Result(False, code, data, hint, say)
