"""Notas — primera aplicación Falken.

Cada nota es un fichero Markdown en ~/Notes (o $NOTES_DIR): la primera línea
"# Título" es el título y el resto el cuerpo. El identificador de una nota es el
nombre del fichero sin ".md", así que las notas se pueden leer, editar y copiar
con cualquier editor, sin la aplicación (principio 2).

Borrar no destruye: mueve la nota a ~/Notes/.trash y devuelve cómo deshacerlo.
"""
import os
import re
import sys
import time
import unicodedata

from falken.app import App
from falken.result import fail, ok

app = App("notes", "0.1.0", title="Notes",
          instructions="The user's notes, as Markdown files. Use list to find a note's id.")

MAX_LIST = 50


def notes_dir():
    return os.environ.get("NOTES_DIR") or os.path.expanduser("~/Notes")


def trash_dir():
    return os.path.join(notes_dir(), ".trash")


def valid_id(note_id):
    return bool(note_id) and "/" not in note_id and "\0" not in note_id \
        and not note_id.startswith(".")


def path_of(note_id, trash=False):
    return os.path.join(trash_dir() if trash else notes_dir(), note_id + ".md")


def slugify(title):
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")[:60].rstrip("-")
    return s or "note"


def unique_id(title):
    base = slugify(title)
    note_id, n = base, 2
    while os.path.exists(path_of(note_id)) or os.path.exists(path_of(note_id, trash=True)):
        note_id, n = f"{base}-{n}", n + 1
    return note_id


def read_note(note_id, trash=False):
    with open(path_of(note_id, trash), encoding="utf-8") as fh:
        text = fh.read()
    first, _, rest = text.partition("\n")
    if first.startswith("# "):
        title, body = first[2:].strip(), rest.lstrip("\n")
    else:
        title, body = note_id, text
    modified = time.strftime("%Y-%m-%d %H:%M",
                             time.localtime(os.path.getmtime(path_of(note_id, trash))))
    return {"id": note_id, "title": title, "body": body.rstrip("\n"), "modified": modified}


def write_note(note_id, title, body):
    os.makedirs(notes_dir(), exist_ok=True)
    tmp = path_of(note_id) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(f"# {title}\n\n{body.rstrip()}\n" if body.strip() else f"# {title}\n")
    os.replace(tmp, path_of(note_id))


def all_ids():
    try:
        names = os.listdir(notes_dir())
    except FileNotFoundError:
        return []
    ids = [n[:-3] for n in names if n.endswith(".md") and not n.startswith(".")]
    return sorted(ids, key=lambda i: os.path.getmtime(path_of(i)), reverse=True)


def not_found(note_id):
    return fail("NOT_FOUND", "Run notes.list to see the ids", {"id": note_id})


ID = {"type": "string", "description": "note id, as given by list"}


@app.capability(
    risk="read", idempotent=True, name="list",
    description="List notes, newest first. With query, only notes whose title or text contain it.",
    params={"query": {"type": "string"}, "limit": {"type": "integer"},
            "offset": {"type": "integer"}})
def list_notes(query=None, limit=20, offset=0):
    limit = max(1, min(limit, MAX_LIST))
    found = []
    for note_id in all_ids():
        n = read_note(note_id)
        if query and query.lower() not in (n["title"] + "\n" + n["body"]).lower():
            continue
        found.append({"id": n["id"], "title": n["title"], "modified": n["modified"]})
    page = found[offset:offset + limit]
    data = {"notes": page, "total": len(found)}
    hint = None
    if offset + limit < len(found):
        data["next_offset"] = offset + limit
        hint = f"More notes: call list with offset={offset + limit}"
    what = f"matching '{query}'" if query else ""
    say = f"{len(found)} notes {what}".replace("  ", " ").strip() + "." if found \
        else f"No notes {what}".strip() + "."
    return ok(data, say=say, hint=hint)


@app.capability(risk="read", idempotent=True, description="Read a note.",
                params={"id": ID}, required=["id"])
def get(id):
    if not valid_id(id) or not os.path.exists(path_of(id)):
        return not_found(id)
    n = read_note(id)
    return ok(n, say=f"{n['title']}: {n['body'][:200]}" if n["body"] else n["title"])


@app.capability(
    risk="create", description="Create a note. Returns its id.",
    params={"title": {"type": "string"}, "body": {"type": "string"}}, required=["title"],
    postcondition={"call": "get", "args": {"id": "$result.data.id"},
                   "expect": {"ok": True, "data": {"title": "$args.title"}}})
def create(title, body=""):
    title = " ".join(title.split())
    if not title:
        return fail("BAD_ARGS", "title must not be empty")
    note_id = unique_id(title)
    write_note(note_id, title, body)
    return ok({"id": note_id}, say=f"Note '{title}' created.",
              undo={"call": "delete", "args": {"id": note_id}})


@app.capability(
    risk="modify", description="Add text at the end of a note.",
    params={"id": ID, "text": {"type": "string"}}, required=["id", "text"],
    postcondition={"call": "get", "args": {"id": "$args.id"},
                   "expect": {"ok": True, "data": {"body": {"$contains": "$args.text"}}}})
def append(id, text):
    if not valid_id(id) or not os.path.exists(path_of(id)):
        return not_found(id)
    if not text.strip():
        return fail("BAD_ARGS", "text must not be empty")
    n = read_note(id)
    body = (n["body"] + "\n" + text.strip()) if n["body"] else text.strip()
    write_note(id, n["title"], body)
    return ok({"id": id}, say=f"Added to '{n['title']}'.")


@app.capability(
    risk="modify", description="Replace the title and/or the whole text of a note.",
    params={"id": ID, "title": {"type": "string"}, "body": {"type": "string"}},
    required=["id"],
    postcondition={"call": "get", "args": {"id": "$args.id"}, "expect": {"ok": True}})
def update(id, title=None, body=None):
    if not valid_id(id) or not os.path.exists(path_of(id)):
        return not_found(id)
    if title is None and body is None:
        return fail("BAD_ARGS", "give title, body or both")
    n = read_note(id)
    new_title = " ".join(title.split()) if title is not None else n["title"]
    if not new_title:
        return fail("BAD_ARGS", "title must not be empty")
    write_note(id, new_title, body if body is not None else n["body"])
    return ok({"id": id}, say=f"Note '{new_title}' updated.")


def preview_delete(id):
    if not valid_id(id) or not os.path.exists(path_of(id)):
        return not_found(id)
    n = read_note(id)
    return ok({"will": f"Move the note '{n['title']}' to the trash",
               "note": {"id": id, "title": n["title"], "modified": n["modified"]}})


@app.capability(
    risk="delete", description="Move a note to the trash (it can be restored).",
    params={"id": ID}, required=["id"], preview=preview_delete,
    postcondition={"call": "get", "args": {"id": "$args.id"}, "expect": {"code": "NOT_FOUND"}})
def delete(id):
    if not valid_id(id) or not os.path.exists(path_of(id)):
        return not_found(id)
    title = read_note(id)["title"]
    os.makedirs(trash_dir(), exist_ok=True)
    if os.path.exists(path_of(id, trash=True)):
        os.remove(path_of(id, trash=True))
    os.replace(path_of(id), path_of(id, trash=True))
    return ok({"id": id}, say=f"Note '{title}' moved to the trash.",
              undo={"call": "restore", "args": {"id": id}})


@app.capability(
    risk="create", description="Bring a note back from the trash.",
    params={"id": ID}, required=["id"],
    postcondition={"call": "get", "args": {"id": "$args.id"}, "expect": {"ok": True}})
def restore(id):
    if not valid_id(id) or not os.path.exists(path_of(id, trash=True)):
        return fail("NOT_IN_TRASH", None, {"id": id})
    if os.path.exists(path_of(id)):
        return fail("ID_TAKEN", "A note with this id already exists", {"id": id})
    os.replace(path_of(id, trash=True), path_of(id))
    return ok({"id": id}, say=f"Note '{read_note(id)['title']}' restored.",
              undo={"call": "delete", "args": {"id": id}})


if __name__ == "__main__":
    app.run()
    sys.exit(0)
