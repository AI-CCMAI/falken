"""Fixture application for the view tests: Markdown files in $DEMO_DIR shown as views."""
import os
import re

from falken.app import App
from falken.result import fail, ok

app = App("demo", "0.1.0", title="Demo")
NAME = re.compile(r"^[A-Za-z0-9_-]+$")


def _dir():
    return os.environ.get("DEMO_DIR", ".")


@app.capability(risk="read", description="Show a document.", view=True,
                params={"name": {"type": "string"}}, required=["name"])
def doc(name):
    path = os.path.join(_dir(), name + ".md")
    if not NAME.match(name) or not os.path.isfile(path):
        return fail("NOT_FOUND", hint="No such document.")
    with open(path, encoding="utf-8") as fh:
        blocks = [b.strip("\n") for b in re.split(r"\n\s*\n", fh.read()) if b.strip()]
    parts = [{"ref": str(i), "text": b} for i, b in enumerate(blocks, 1)]
    view = {"kind": "document", "title": name.capitalize(), "status": f"{len(parts)} parts",
            "parts": parts}
    return ok({"title": name.capitalize()}, view=view)


@app.capability(risk="read", description="List the documents.", view=True)
def index():
    items = []
    for i, f in enumerate(sorted(os.listdir(_dir())), 1):
        if f.endswith(".md"):
            n = f[:-3]
            size = os.path.getsize(os.path.join(_dir(), f))
            items.append({"ref": str(len(items) + 1), "text": n, "detail": f"{size} bytes",
                          "choose": {"call": "doc", "args": {"name": n}}})
    return ok({"count": len(items)}, view={"kind": "list", "title": "Documents",
                                           "status": f"{len(items)} documents", "items": items})


@app.capability(risk="modify", description="Change something (not a view).")
def poke():
    return ok({})


if __name__ == "__main__":
    app.run()
