"""End-to-end tests: the host and the Notes application, over real MCP.

    python3 -m unittest discover -s tests
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))
sys.path.insert(0, os.path.join(ROOT, "apps", "notes"))

from falken import host, mcp  # noqa: E402
import notes_app  # noqa: E402

SHOPPING = "Para el sábado, en el mercado.\n\n- pan\n- leche\n- tomates\n\nPreguntar por el queso de oveja."
# A stand-in for the view's window: it holds the view's lock until the request says close
FAKE_VIEW = ("import fcntl, json, os, sys, time\n"
             "from falken import host\n"
             "fd = os.open(host.view_lock_path(sys.argv[1]), os.O_RDWR | os.O_CREAT, 0o600)\n"
             "fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "while (host.read_view_request(sys.argv[1]) or {'close': True}).get('close') is not True:\n"
             "    time.sleep(0.05)\n")


def bare(parts):
    """The parts of a note without the fence the agent gets them in (and it must be there)."""
    out = {}
    for ref, text in parts.items():
        assert text.startswith("<note-text>") and text.endswith("</note-text>"), text
        out[ref] = text[len("<note-text>"):-len("</note-text>")]
    return out


class Sandbox(unittest.TestCase):
    """Every test has its own notes folder, log and state."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"NOTES_DIR": os.path.join(t, "Notes"), "FALKEN_APPS": os.path.join(ROOT, "apps"),
                    "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"),
                    "FALKEN_STATE": os.path.join(t, "state"),
                    "FALKEN_RUNTIME": os.path.join(t, "run"), "FALKEN_VIEW_CMD": "none"}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        if os.path.isdir(self.env["FALKEN_RUNTIME"]):
            host.write_view_request("notes", {"close": True})  # no stand-in window outlives its test
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test")

    def good(self, target, token=None, **args):
        r = self.call(target, token, **args)
        self.assertTrue(r.ok, host.as_dict(r))
        return r

    def sure(self, target, **args):
        """A call that asks first: the user says yes."""
        r = self.call(target, **args)
        self.assertEqual(r.code, "CONFIRM_REQUIRED", host.as_dict(r))
        return self.good(target, r.confirm, **args)

    def audit(self):
        with open(self.env["FALKEN_AUDIT"]) as fh:
            return [json.loads(line) for line in fh]

    def text(self, note_id):
        with open(os.path.join(self.env["NOTES_DIR"], note_id + ".md"), encoding="utf-8") as fh:
            return fh.read()

    def write(self, note_id, text):
        os.makedirs(self.env["NOTES_DIR"], exist_ok=True)
        with open(os.path.join(self.env["NOTES_DIR"], note_id + ".md"), "w", encoding="utf-8") as fh:
            fh.write(text)

    def parts(self, note):
        return list(bare(self.good("notes.get", note=note).data["parts"]).values())


class ProfileTest(Sandbox):
    def test_tools_carry_mcp_annotations_and_falken_meta(self):
        client = host.connect(host.load_manifests()["notes"])
        try:
            self.assertEqual(client.server_info["name"], "notes")
            self.assertEqual(client.protocol_version, mcp.LATEST)
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        self.assertEqual(set(tools), {"list", "find", "get", "state", "show", "browse", "create", "add", "change",
                                      "remove", "rewrite", "rename", "delete", "restore", "revert"})
        self.assertTrue(tools["get"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["delete"]["annotations"]["destructiveHint"])
        self.assertEqual(tools["delete"]["_meta"]["falken/risk"], "delete")
        self.assertTrue(tools["delete"]["_meta"]["falken/preview"])
        for t in tools.values():
            self.assertIn("falken/risk", t["_meta"])
        # Only reading may put something on the screen
        self.assertEqual({n for n, t in tools.items() if t["_meta"].get("falken/view")}, {"show", "browse"})
        self.assertEqual(tools["show"]["_meta"]["falken/risk"], "read")
        # The plumbing of checks and of undo is not offered to the agent
        self.assertEqual({n for n, t in tools.items() if t["_meta"].get("falken/listed") is False},
                         {"state", "revert", "browse"})
        listed = [c["name"] for c in host.list_caps("notes").data["notes"]]
        self.assertNotIn("revert", listed)
        self.assertIn("add", listed)
        # The free text of a capability is marked with a standard JSON Schema word
        self.assertEqual(tools["add"]["inputSchema"]["properties"]["text"]["contentMediaType"], "text/markdown")

    def test_bad_args(self):
        self.assertEqual(self.call("notes.get").code, "BAD_ARGS")
        self.assertEqual(self.call("notes.get", note=3).code, "BAD_ARGS")
        self.assertEqual(self.call("notes.nothing").code, "UNKNOWN_CAPABILITY")
        self.assertEqual(self.call("nothing.get").code, "UNKNOWN_APP")

    def test_an_application_that_does_not_start(self):
        apps = os.path.join(self.tmp.name, "apps")
        os.makedirs(apps)
        with open(os.path.join(apps, "broken.json"), "w") as fh:
            json.dump({"name": "broken", "command": ["/nonexistent/program"]}, fh)
        with open(os.path.join(apps, "silent.json"), "w") as fh:
            json.dump({"name": "silent", "command": ["true"]}, fh)
        os.environ["FALKEN_APPS"] = apps
        self.assertEqual(self.call("broken.x").code, "APP_BROKEN")
        self.assertEqual(self.call("silent.x").code, "APP_BROKEN")

    def test_cli_contract(self):
        out = subprocess.run([os.path.join(ROOT, "bin", "falken-host"), "call", "notes.create",
                              "--args", '{"title": "Desde la CLI"}'],
                             capture_output=True, text=True, env={**os.environ})
        self.assertEqual(out.returncode, 0, out.stderr)
        d = json.loads(out.stdout)
        self.assertEqual({"ok", "code", "data", "hint", "confirm"} - set(d), set())
        self.assertTrue(d["verified"])
        self.assertEqual(d["say"], "Note 'Desde la CLI' created.")

    def test_audit_log(self):
        self.call("notes.create", title="A")
        self.call("notes.delete", note="a")
        entries = self.audit()
        self.assertEqual([e["event"] for e in entries], ["call", "confirmation_requested"])
        self.assertEqual(entries[0]["request"], "test")
        self.assertIs(entries[0]["verified"], True)
        self.assertTrue(entries[0]["id"] and entries[0]["id"] != entries[1]["id"])
        self.assertIn("notes.create", host.describe(entries[0]))


class NotesTest(Sandbox):
    def test_create_is_verified_and_stored_as_markdown(self):
        r = self.good("notes.create", title="Lista de la compra", text="- pan")
        self.assertIs(r.verified, True)
        self.assertEqual(r.data["id"], "lista-de-la-compra")
        self.assertEqual(self.text("lista-de-la-compra"), "# Lista de la compra\n\n- pan\n")
        self.assertEqual(r.undo, {"call": "delete", "args": {"note": "lista-de-la-compra"}})

    def test_a_second_note_with_the_same_title_is_refused(self):
        self.good("notes.create", title="Compra")
        r = self.call("notes.create", title="  COMPRA ", text="- leche")
        self.assertEqual(r.code, "TITLE_EXISTS")
        self.assertIn("notes.add, with note compra", r.hint)
        self.assertEqual(self.good("notes.list").data["total"], 1)

    def test_get_gives_numbered_parts(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        d = self.good("notes.get", note="compra").data
        self.assertEqual(bare(d["parts"]), {"1": "Para el sábado, en el mercado.", "2": "- pan", "3": "- leche",
                                      "4": "- tomates", "5": "Preguntar por el queso de oveja."})
        self.assertEqual((d["total"], d["title"]), (5, "Compra"))

    def test_a_long_note_is_read_in_pieces(self):
        body = "\n\n".join(f"Paragraph {i} " + "word " * 80 for i in range(1, 31))
        self.good("notes.create", title="Long", text=body)
        first = self.good("notes.get", note="long")
        self.assertEqual(first.data["total"], 30)
        self.assertLess(len(json.dumps(first.data)), 4000)
        nxt = first.data["next"]
        self.assertIn(f"notes.get with start {nxt}", first.hint)
        second = self.good("notes.get", note="long", start=nxt).data
        self.assertEqual(list(second["parts"])[0], str(nxt))

    def test_a_search_says_where_it_found_the_words(self):
        self.write("coche", "# Coche\n\nITV antes del 30 de marzo.\n\nMatrícula 4821 KLM.\n")
        self.write("compra", "# Lista de la compra\n\n- pan\n- leche\n")
        r = self.good("notes.find", words="matricula")
        self.assertEqual([(n["id"], bare(n["found"])) for n in r.data["notes"]], [("coche", {"2": "Matrícula 4821 KLM."})])
        # the words that say nothing ("de", "mi") do not count; a title is searched too
        r = self.good("notes.find", words="la matrícula de mi coche")
        self.assertEqual([n["id"] for n in r.data["notes"]], ["coche"])
        self.assertEqual(r.say, "1 note with 'la matrícula de mi coche'.")
        self.assertNotIn("found", self.good("notes.list").data["notes"][0])

    def test_a_search_with_a_word_too_many_still_finds(self):
        self.write("coche", "# Coche\n\nMatrícula 4821 KLM.\n")
        self.write("compra", "# Lista de la compra\n\n- pan\n")
        r = self.good("notes.find", words="number plate matrícula coche")
        self.assertEqual([n["id"] for n in r.data["notes"]], ["coche"])
        self.assertEqual(r.say, "No note has all of 'number plate matrícula coche'; 1 note has part of it.")
        self.assertEqual(self.good("notes.find", words="nothing like this").say, "No notes with 'nothing like this'.")

    def test_changing_a_part_for_the_same_text_says_nothing_was_changed(self):
        self.write("compra", "# Compra\n\n- pan\n- leche\n")
        for text in ("- leche", "leche"):
            r = self.call("notes.change", note="compra", part=2, text=text)
            self.assertEqual(r.code, "NO_CHANGE")
            self.assertIn("notes.remove", r.hint)
        self.assertEqual(self.text("compra"), "# Compra\n\n- pan\n- leche\n")

    def test_a_change_says_what_the_part_said_and_says(self):
        self.write("cita", "# Cita\n\nEl jueves 12 a las 10:30 con la doctora Ruiz.\n\nLlevar la radiografía.\n")
        r = self.good("notes.change", note="cita", part=1, text="El jueves 12 a las 11:15 con la doctora Ruiz.")
        self.assertEqual(r.data["was"], "El jueves 12 a las 10:30 con la doctora Ruiz.")
        self.assertEqual(r.data["now"], "El jueves 12 a las 11:15 con la doctora Ruiz.")
        self.assertIsNone(r.hint)
        # Only the piece that changes, in place of the whole part: done, and said so that it can be put right
        r = self.good("notes.change", note="cita", part=1, text="11:15")
        self.assertEqual(r.data["now"], "11:15")
        self.assertIn("(notes.change)", r.hint)

    def test_taking_every_part_out_says_the_note_is_still_there(self):
        self.write("viaje", "# Viaje\n\n- bicis\n- museo\n")
        self.assertIsNone(self.good("notes.remove", note="viaje", part="1").hint)
        r = self.good("notes.remove", note="viaje", part="1")
        self.assertEqual(r.data["total"], 0)
        self.assertIn("notes.delete", r.hint)
        self.assertEqual(self.text("viaje"), "# Viaje\n")

    def test_taking_out_every_part_of_a_note_with_several_is_refused(self):
        self.write("viaje", "# Viaje\n\n- bicis\n- museo\n")
        for part in ("1-2", "2,1"):
            r = self.call("notes.remove", note="viaje", part=part)
            self.assertEqual(r.code, "WOULD_EMPTY")
            self.assertIn("notes.rewrite with an empty text", r.hint)
            self.assertIn("notes.delete", r.hint)
        self.assertEqual(self.text("viaje"), "# Viaje\n\n- bicis\n- museo\n")
        self.assertFalse(os.path.exists(os.path.join(self.env["NOTES_DIR"], ".versions")))
        self.good("notes.remove", note="viaje", part="1")  # one part less is fine

    def test_a_file_name_is_not_a_note(self):
        self.write("compra", "# Compra\n\n- pan\n")
        for said in ("apuntes-lunes.txt", "Documents/maleta.txt", "Documentos/maleta", "reunion.docx "):
            r = self.call("notes.get", note=said)
            self.assertEqual(r.code, "NOT_FOUND")
            self.assertIn("is the name of a file", r.hint)
        self.assertNotIn("name of a file", self.call("notes.get", note="la reunión del lunes").hint)
        self.assertNotIn("name of a file", self.call("notes.get", note="v. 2").hint)
        self.assertNotIn("name of a file", self.call("notes.get", note="reunion.md").hint)   # (a note's own file)
        self.assertEqual(self.good("notes.get", note="compra").data["id"], "compra")

    def test_a_search_that_finds_nothing_says_not_to_try_fewer_words(self):
        self.write("compra", "# Compra\n\n- pan\n")
        r = self.good("notes.find", words="seguro del coche")
        self.assertEqual(r.data["total"], 0)
        self.assertIn("fewer of the same words will find nothing", r.hint)
        self.assertNotIn("fewer", self.good("notes.find", words="pan integral").hint)   # one of the words is there
        self.assertIsNone(self.good("notes.list").hint if not self.good("notes.list").data["total"] else None)

    def test_hints_name_capabilities_as_the_host_knows_them(self):
        """notes.show, never a command of one host ('notes show <id>')."""
        import re
        with open(notes_app.__file__, encoding="utf-8") as f:
            source = f.read()
        self.assertEqual(re.findall(r"notes (?:show|get|add|remove|delete|find|list|create|change|restore|rewrite) ", source), [])

    def test_a_title_is_given_to_the_agent_clean_and_short(self):
        raw = "Viaje\u202e a Roma\u200b " + "muy " * 40 + "largo"
        self.write("viaje", f"# {raw}\n\nx\n")
        shown = notes_app.shown(raw)
        self.assertLessEqual(len(shown), 80)
        self.assertTrue(shown.endswith("…") and shown.startswith("Viaje a Roma muy"))
        self.assertNotIn("\u202e", shown)
        self.assertEqual(notes_app.shown("a\tb\x00c\x1b[0m"), "a bc[0m")
        shown_view = host.call("notes.show", {"note": "viaje"}, views=False)
        self.assertEqual(shown_view.view["title"], shown)
        for r in (self.good("notes.get", note="viaje"), shown_view):
            self.assertEqual(r.data["title"], shown)
            self.assertIn(shown, r.say)
            self.assertNotIn("\u202e", json.dumps(host.as_dict(r), ensure_ascii=False))
        r = self.good("notes.list")
        self.assertEqual(r.data["notes"][0]["title"], shown)
        r = self.call("notes.change", note="viaje", part=9, text="y")
        self.assertIn(shown, r.hint)
        self.good("notes.add", note="viaje", text="y")
        self.assertTrue(self.text("viaje").startswith(f"# {raw}\n"))  # the file is not changed
        r = self.call("notes.delete", note="viaje")
        self.assertEqual(r.data["will"], f"Move the note '{shown}' to the trash")

    def test_a_long_title_made_by_the_agent_is_answered_short_and_verified(self):
        r = self.good("notes.create", title="T" * 120)
        self.assertEqual(len(r.data["title"]), 80)
        self.assertIs(r.verified, True)
        r = self.good("notes.rename", note=r.data["id"], title="U\u200b" * 100)
        self.assertEqual(len(r.data["title"]), 80)
        self.assertIs(r.verified, True)

    def test_the_trash_never_loses_a_note_to_another_with_the_same_id(self):
        trash = os.path.join(self.env["NOTES_DIR"], ".trash")
        for text in ("one", "two", "three"):
            self.write("viaje", f"# Viaje\n\n{text}\n")
            self.sure("notes.delete", note="viaje")
        self.assertEqual(sorted(os.listdir(trash)), ["viaje-2.md", "viaje-3.md", "viaje.md"])
        said = {n: open(os.path.join(trash, n)).read().split("\n")[2] for n in os.listdir(trash)}
        self.assertEqual(said, {"viaje.md": "three", "viaje-2.md": "one", "viaje-3.md": "two"})
        self.assertEqual(len(notes_app.all_ids(trash=True)), 3)
        r = self.good("notes.restore", note="viaje-2")  # a renamed one is an ordinary id
        self.assertEqual(r.data["id"], "viaje-2")
        self.assertIn("one", self.text("viaje-2"))
        self.assertEqual(sorted(os.listdir(trash)), ["viaje-3.md", "viaje.md"])

    def test_rewriting_with_nothing_leaves_the_note_empty_once_the_user_says_yes(self):
        self.write("viaje", "# Viaje\n\n- bicis\n- museo\n")
        r = self.call("notes.rewrite", note="viaje", text="  \n")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["will"], "Leave the note 'Viaje' with nothing in it")
        self.assertIn("- bicis", self.text("viaje"))
        self.good("notes.rewrite", r.confirm, note="viaje", text="  \n")
        self.assertEqual(self.text("viaje"), "# Viaje\n")

    def test_rewrite_asks_first_and_says_what_it_will_replace(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.call("notes.rewrite", note="compra", text="Nada.")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data["will"], "Replace everything the note 'Compra' says (5 parts) with a new text")
        self.assertIn("tomates", self.text("compra"))
        r = self.good("notes.rewrite", r.confirm, note="compra", text="Nada.")
        self.assertIs(r.verified, True)
        self.assertEqual(self.text("compra"), "# Compra\n\nNada.\n")

    def test_many_notes_are_listed_in_pages(self):
        for i in range(notes_app.MAX_LIST + 3):
            self.write(f"n{i:02d}", f"# Note {i}\n")
        first = self.good("notes.list")
        self.assertEqual((len(first.data["notes"]), first.data["total"]), (notes_app.MAX_LIST, notes_app.MAX_LIST + 3))
        self.assertIn(f"notes.list and offset {notes_app.MAX_LIST}", first.hint)
        self.assertEqual(len(self.good("notes.list", offset=first.data["next_offset"]).data["notes"]), 3)
        self.assertEqual(self.good("notes.find", words="note 11").say, "1 note with 'note 11'.")

    def test_list_and_search_without_capitals_or_accents(self):
        self.good("notes.create", title="Compra")
        self.good("notes.create", title="Ideas", text="un estándar para apps")
        r = self.good("notes.find", words="ESTANDAR apps")
        self.assertEqual([n["id"] for n in r.data["notes"]], ["ideas"])
        self.assertEqual(self.good("notes.list").data["total"], 2)
        self.assertEqual(self.good("notes.find", words="nada de esto").data["notes"], [])

    def test_notes_written_outside_the_app_are_visible_and_keep_their_form(self):
        self.write("Diario", "sin título\n")
        self.assertEqual(self.good("notes.get", note="Diario").data["title"], "Diario")
        self.good("notes.add", note="diario", text="otra línea")
        self.assertEqual(self.text("Diario"), "sin título\n\notra línea\n")  # no title line was invented

    def test_path_traversal_is_rejected(self):
        self.assertEqual(self.call("notes.get", note="../../etc/passwd").code, "NOT_FOUND")
        self.assertEqual(self.call("notes.revert", id="../x", version="y").code, "NOT_FOUND")
        self.good("notes.create", title="A", text="x")
        self.good("notes.add", note="a", text="y")
        self.assertEqual(self.call("notes.revert", id="a", version="../../a").code, "NO_SUCH_VERSION")

    # --- Which note is meant ------------------------------------------------

    def test_a_note_is_found_by_what_the_user_said(self):
        self.good("notes.create", title="Lista de la compra", text="- pan")
        self.good("notes.create", title="Súper ideas")
        for said in ("lista-de-la-compra", "Lista de la compra", "LISTA DE LA COMPRA", "la nota de la compra",
                     "compra", "my COMPRA note", "lista-de-la-compra.md"):
            self.assertEqual(self.good("notes.get", note=said).data["id"], "lista-de-la-compra", said)
        self.assertEqual(self.good("notes.get", note="super").data["id"], "super-ideas")

    def test_several_matches_ask_which_and_none_lists_what_there_is(self):
        self.good("notes.create", title="Compra semanal")
        self.good("notes.create", title="Compra de Navidad")
        r = self.call("notes.get", note="compra")
        self.assertEqual(r.code, "AMBIGUOUS")
        self.assertEqual({n["id"] for n in r.data["notes"]}, {"compra-semanal", "compra-de-navidad"})
        r = self.call("notes.add", note="coche", text="ITV en marzo")
        self.assertEqual(r.code, "NOT_FOUND")
        self.assertEqual(set(r.data["notes"]), {"Compra semanal", "Compra de Navidad"})
        self.assertEqual(self.call("notes.get", note="la nota").code, "NOT_FOUND")  # words that say nothing

    # --- Adding ------------------------------------------------------------------

    def test_add_at_the_end_after_a_part_and_at_the_start(self):
        self.good("notes.create", title="Viaje", text="Salimos el lunes.\n\nVolvemos el viernes.")
        r = self.good("notes.add", note="viaje", text="Llevar el pasaporte.")
        self.assertIs(r.verified, True)
        self.assertEqual((r.data["part"], r.data["total"]), (3, 3))
        self.good("notes.add", note="viaje", text="Hotel en el centro.", after=1)
        self.good("notes.add", note="viaje", text="## Plan", after=0)
        self.assertEqual(self.parts("viaje"), ["## Plan", "Salimos el lunes.", "Hotel en el centro.",
                                               "Volvemos el viernes.", "Llevar el pasaporte."])
        self.assertEqual(self.call("notes.add", note="viaje", text="x", after=9).code, "NO_SUCH_PART")
        self.assertEqual(self.call("notes.add", note="viaje", text="  \n").code, "BAD_ARGS")

    def test_a_short_line_added_to_a_list_joins_it(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        self.good("notes.add", note="compra", text="huevos", after=4)
        self.assertEqual(self.text("compra"), "# Compra\n\nPara el sábado, en el mercado.\n\n- pan\n- leche\n"
                                              "- tomates\n- huevos\n\nPreguntar por el queso de oveja.\n")
        # At the end of this note there is a sentence, not a list: what is added stays a paragraph
        self.good("notes.add", note="compra", text="harina")
        self.assertEqual(self.parts("compra")[-1], "harina")

    def test_several_lines_become_several_items_and_a_sentence_does_not(self):
        self.good("notes.create", title="Maleta", text="- camisas\n- zapatos")
        self.good("notes.add", note="maleta", text="cargador\ngafas de sol")
        self.assertEqual(self.text("maleta"), "# Maleta\n\n- camisas\n- zapatos\n- cargador\n- gafas de sol\n")
        self.good("notes.add", note="maleta", text="El vuelo sale a las 7:40 de la T4.")
        self.assertEqual(self.text("maleta").split("\n")[-3:], ["", "El vuelo sale a las 7:40 de la T4.", ""])

    def test_short_lines_given_by_the_agent_are_stored_as_items(self):
        self.good("notes.create", title="Compra", text="pepinos\npollo\ncarne")
        self.assertEqual(self.text("compra"), "# Compra\n\n- pepinos\n- pollo\n- carne\n")
        self.good("notes.create", title="Viaje", text="Salimos el sábado.\nVolvemos el lunes.")
        self.assertEqual(self.text("viaje"), "# Viaje\n\nSalimos el sábado.\nVolvemos el lunes.\n")
        self.good("notes.add", note="viaje", text="billetes\nmaleta\npasaportes")
        self.assertEqual(self.parts("viaje")[-3:], ["- billetes", "- maleta", "- pasaportes"])
        self.sure("notes.rewrite", note="compra", text="Para hoy\n\nleche\nhuevos")
        self.assertEqual(self.text("compra"), "# Compra\n\nPara hoy\n\n- leche\n- huevos\n")

    def test_what_the_person_wrote_by_hand_is_not_turned_into_a_list(self):
        self.write("hand", "# Hand\n\nuno\ndos\ntres\n")
        self.sure("notes.rewrite", note="hand", text="uno\ndos\ntres\n\ncuatro\ncinco")
        self.assertEqual(self.text("hand"), "# Hand\n\nuno\ndos\ntres\n\n- cuatro\n- cinco\n")
        prose = "Esta es una frase larga que alguien ajusto a mano\nen varias lineas para que quepa en pantalla"
        self.good("notes.create", title="Prosa", text=prose)
        self.assertEqual(self.text("prosa"), "# Prosa\n\n" + prose + "\n")

    def test_a_task_list_and_a_numbered_list_go_on_in_their_own_form(self):
        self.good("notes.create", title="Tareas", text="- [x] llamar al banco\n- [ ] pedir cita")
        self.good("notes.add", note="tareas", text="renovar el DNI")
        self.assertEqual(self.parts("tareas")[-1], "- [ ] renovar el DNI")
        self.good("notes.create", title="Pasos", text="1. abrir\n2. mezclar\n3. hornear")
        self.good("notes.add", note="pasos", text="amasar", after=2)
        self.assertEqual(self.parts("pasos"), ["1. abrir", "2. mezclar", "3. amasar", "4. hornear"])
        self.good("notes.add", note="pasos", text="precalentar el horno", after=0)
        self.assertEqual(self.parts("pasos")[:2], ["1. precalentar el horno", "2. abrir"])
        self.assertEqual(self.parts("pasos")[-1], "5. hornear")

    def test_a_spaced_list_stays_spaced(self):
        self.good("notes.create", title="Ideas", text="- una\n\n- dos")
        self.good("notes.add", note="ideas", text="tres")
        self.assertEqual(self.text("ideas"), "# Ideas\n\n- una\n\n- dos\n\n- tres\n")

    # --- Changing and taking out ------------------------------------------------

    def test_change_one_part_keeps_the_rest_and_the_list(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.good("notes.change", note="compra", part=3, text="leche de avena")
        self.assertIs(r.verified, True)
        self.assertEqual(self.parts("compra"), ["Para el sábado, en el mercado.", "- pan", "- leche de avena",
                                                "- tomates", "Preguntar por el queso de oveja."])
        self.good("notes.change", note="compra", part=1, text="Para el **domingo**.")
        self.assertTrue(self.text("compra").startswith("# Compra\n\nPara el **domingo**.\n\n- pan\n"))
        self.assertEqual(self.call("notes.change", note="compra", part=9, text="x").code, "NO_SUCH_PART")
        r = self.call("notes.change", note="compra", part=2, text="")
        self.assertEqual(r.code, "BAD_ARGS")
        self.assertIn("To take part 2 out: notes.remove", r.hint)

    def test_a_list_item_changed_into_a_paragraph_does_not_swallow_its_neighbours(self):
        self.good("notes.create", title="N", text="- a\n- b\n- c")
        self.good("notes.change", note="n", part=2, text="Un párrafo entero, con su punto.\nY otra línea.")
        self.assertEqual(self.parts("n"), ["- a", "Un párrafo entero, con su punto.\nY otra línea.", "- c"])

    def test_remove_one_several_and_a_range(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.good("notes.remove", note="compra", part="3")
        self.assertEqual(r.data["removed"], ["- leche"])
        self.assertEqual(self.text("compra"), "# Compra\n\nPara el sábado, en el mercado.\n\n- pan\n- tomates\n\n"
                                              "Preguntar por el queso de oveja.\n")
        self.good("notes.remove", note="compra", part="1, 4")
        self.assertEqual(self.parts("compra"), ["- pan", "- tomates"])
        self.good("notes.remove", note="compra", part="1")
        self.good("notes.remove", note="compra", part="1")
        self.assertEqual(self.text("compra"), "# Compra\n")
        for bad in ("0", "3", "2-1", "x", ""):
            self.assertEqual(self.call("notes.remove", note="compra", part=bad).code, "NO_SUCH_PART", bad)

    def test_a_numbered_list_closes_up_when_an_item_goes(self):
        self.good("notes.create", title="Pasos", text="Antes.\n\n1. abrir\n2. mezclar\n3. amasar\n4. hornear")
        self.good("notes.remove", note="pasos", part="4,2")
        self.assertEqual(self.parts("pasos"), ["Antes.", "1. mezclar", "2. hornear"])
        # A list that did not count (1. 1. 1.) is left as its owner wrote it
        self.good("notes.create", title="Vago", text="1. a\n1. b\n1. c")
        self.good("notes.remove", note="vago", part="2")
        self.assertEqual(self.parts("vago"), ["1. a", "1. c"])

    def test_rewrite_replaces_the_text_and_keeps_the_title(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.sure("notes.rewrite", note="compra", text="Nada que comprar.")
        self.assertIs(r.verified, True)
        self.assertEqual(self.text("compra"), "# Compra\n\nNada que comprar.\n")

    def test_rename_moves_the_file_and_the_old_name_still_finds_it(self):
        self.good("notes.create", title="Compra", text="- pan")
        self.good("notes.add", note="compra", text="leche")
        r = self.good("notes.rename", note="compra", title="Súper del sábado")
        self.assertEqual(r.data["id"], "super-del-sabado")
        self.assertIs(r.verified, True)
        self.assertFalse(os.path.exists(os.path.join(self.env["NOTES_DIR"], "compra.md")))
        self.assertTrue(self.text("super-del-sabado").startswith("# Súper del sábado\n"))
        self.assertEqual(self.good("notes.get", note="compra").data["id"], "super-del-sabado")
        self.good("notes.create", title="Otra")
        self.assertEqual(self.call("notes.rename", note="otra", title="súper del sábado").code, "TITLE_EXISTS")

    # --- Deleting ---------------------------------------------------------------

    def test_delete_needs_confirmation_then_runs_verified(self):
        self.good("notes.create", title="Borrar esto")
        r = self.call("notes.delete", note="borrar esto")
        self.assertEqual((r.ok, r.code), (False, "CONFIRM_REQUIRED"))
        self.assertIn("Borrar esto", r.data["will"])
        token = r.confirm
        self.assertTrue(os.path.exists(os.path.join(self.env["NOTES_DIR"], "borrar-esto.md")))
        # A token is no good for other arguments
        self.assertEqual(self.call("notes.delete", token, note="otra").code, "CONFIRM_INVALID")
        token = self.call("notes.delete", note="borrar esto").confirm
        r = self.good("notes.delete", token, note="borrar esto")
        self.assertIs(r.verified, True)
        self.assertEqual(self.call("notes.get", note="borrar-esto").code, "NOT_FOUND")
        self.assertIn("notes.restore", self.call("notes.get", note="borrar-esto").hint)
        # ...and it is used up
        self.good("notes.restore", note="borrar esto")
        self.assertEqual(self.call("notes.delete", token, note="borrar esto").code, "CONFIRM_INVALID")

    def test_preview_of_missing_note_fails_without_token(self):
        r = self.call("notes.delete", note="no-existe")
        self.assertEqual(r.code, "NOT_FOUND")
        self.assertIsNone(r.confirm)

    def test_restore(self):
        self.good("notes.create", title="A", text="x")
        self.good("notes.delete", self.call("notes.delete", note="a").confirm, note="a")
        self.assertEqual(self.call("notes.restore", note="b").code, "NOT_IN_TRASH")
        self.assertIs(self.good("notes.restore", note="a").verified, True)
        self.assertEqual(self.text("a"), "# A\n\nx\n")


class UndoTest(Sandbox):
    def test_changes_are_taken_back_one_by_one_newest_first(self):
        self.good("notes.create", title="Compra", text="- pan")
        self.good("notes.add", note="compra", text="leche")
        self.good("notes.add", note="compra", text="huevos")
        self.good("notes.remove", note="compra", part="1")
        self.assertEqual(self.parts("compra"), ["- leche", "- huevos"])
        r = host.undo("notes")
        self.assertTrue(r.ok and r.verified, host.as_dict(r))
        self.assertEqual(r.data["undid"]["action"], "notes.remove")
        self.assertEqual(self.parts("compra"), ["- pan", "- leche", "- huevos"])
        self.assertEqual(host.undo().data["undid"]["action"], "notes.add")
        self.assertEqual(self.parts("compra"), ["- pan", "- leche"])
        host.undo("notes")
        self.assertEqual(self.text("compra"), "# Compra\n\n- pan\n")
        # A new change after undoing is the next thing undone
        self.sure("notes.rewrite", note="compra", text="Otra cosa.")
        self.assertEqual(host.undo("notes").data["undid"]["action"], "notes.rewrite")
        self.assertEqual(self.text("compra"), "# Compra\n\n- pan\n")

    def test_undoing_a_new_note_is_a_delete_and_asks_first(self):
        self.good("notes.create", title="Compra")
        r = host.undo("notes")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertTrue(os.path.exists(os.path.join(self.env["NOTES_DIR"], "compra.md")))
        r = host.undo("notes", r.confirm)
        self.assertTrue(r.ok, host.as_dict(r))
        self.assertFalse(os.path.exists(os.path.join(self.env["NOTES_DIR"], "compra.md")))
        r = host.undo("notes")
        self.assertEqual(r.code, "NOTHING_TO_UNDO")

    def test_undo_of_a_delete_and_of_a_rename(self):
        self.good("notes.create", title="Compra", text="- pan")
        self.good("notes.rename", note="compra", title="Súper")
        self.assertTrue(host.undo("notes").ok)
        self.assertEqual(self.text("compra"), "# Compra\n\n- pan\n")
        self.good("notes.delete", self.call("notes.delete", note="compra").confirm, note="compra")
        r = host.undo("notes")
        self.assertEqual(r.data["undid"]["action"], "notes.delete")
        self.assertEqual(self.text("compra"), "# Compra\n\n- pan\n")

    def test_nothing_to_undo_and_reads_are_not_undone(self):
        self.assertEqual(host.undo("notes").code, "NOTHING_TO_UNDO")
        self.assertEqual(host.undo("nothing").code, "UNKNOWN_APP")
        self.write("a", "# A\n\nx\n")
        self.good("notes.get", note="a")
        self.assertEqual(host.undo().code, "NOTHING_TO_UNDO")

    def test_undo_belongs_to_one_conversation(self):
        host.call("notes.create", {"title": "Uno"}, session="a")
        host.call("notes.create", {"title": "Dos"}, session="b")
        host.call("notes.add", {"note": "uno", "text": "x"}, session="a")
        self.assertEqual({e["session"] for e in self.audit()}, {"a", "b"})
        self.assertEqual(host.last_undoable(session="b")["capability"], "create")
        self.assertEqual(host.last_undoable(session="a")["capability"], "add")
        self.assertEqual(host.last_undoable()["capability"], "add")  # no session: as before
        self.assertIsNone(host.last_undoable(session="c"))
        r = host.undo("notes", session="b")  # b's create is a delete when taken back: it asks, a's add is not touched
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertIn("Dos", r.data["will"])
        self.assertIn("x", self.text("uno"))
        r = host.undo("notes", session="a")  # takes back its own add, not b's create
        self.assertEqual(r.data["undid"]["action"], "notes.add")
        self.assertEqual(self.text("uno"), "# Uno\n")
        r = host.undo("notes", session="c")  # others have changes, this one has none
        self.assertEqual(r.code, "NOTHING_TO_UNDO")
        self.assertEqual(r.hint, "There is no change of this conversation left to take back. Tell the user.")
        self.assertTrue(os.path.exists(os.path.join(self.env["NOTES_DIR"], "dos.md")))

    def test_nothing_to_undo_at_all_keeps_its_hint(self):
        r = host.undo("notes", session="a")
        self.assertEqual(r.hint, "There is no change left to take back. Tell the user.")

    def test_the_log_keeps_the_start_of_a_long_text_and_its_length(self):
        long_text = "- " + "palabra " * 100
        self.good("notes.create", title="Larga", text=long_text)
        e = [x for x in self.audit() if x["event"] == "call"][-1]
        self.assertEqual(e["args"]["title"], "Larga")
        self.assertEqual(e["args"]["text"], {"cut": long_text[:60] + "…", "chars": len(long_text)})
        self.assertLess(len(json.dumps(e["args"])), 200)
        self.assertIn(long_text.strip()[:30], self.text("larga"))  # the note itself has all of it
        self.good("notes.add", note="larga", text="eggs")
        e = [x for x in self.audit() if x["event"] == "call"][-1]
        self.assertEqual(e["args"]["text"], {"cut": "eggs", "chars": 4})
        self.assertIn("text=", host.describe(e))

    def test_a_confirmation_waiting_for_a_long_text_still_runs_it_whole(self):
        long_text = "x" * 300
        self.good("notes.create", title="Larga", text="a")
        r = self.call("notes.rewrite", note="larga", text=long_text)
        asked = [x for x in self.audit() if x["event"] == "confirmation_requested"][-1]
        self.assertEqual(asked["args"]["text"]["chars"], 300)
        self.good("notes.rewrite", r.confirm, note="larga", text=long_text)
        self.assertIn(long_text, self.text("larga"))
        ran = [x for x in self.audit() if x["event"] == "call"][-1]
        self.assertEqual(ran["args"]["text"]["chars"], 300)

    def test_expired_confirmations_are_dropped_from_the_file(self):
        os.makedirs(self.env["FALKEN_STATE"])
        path = os.path.join(self.env["FALKEN_STATE"], "pending.json")
        with open(path, "w") as fh:
            json.dump({"old": {"target": "notes.delete", "args": {}, "expires": time.time() - 5}}, fh)
        self.good("notes.create", title="A")
        r = self.call("notes.delete", note="a")
        with open(path) as fh:
            kept = json.load(fh)
        self.assertEqual(len(kept), 1)
        self.assertNotIn("old", kept)
        host._save_pending({"old": {"target": "x", "args": {}, "expires": 1}, **kept})
        with open(path) as fh:
            self.assertEqual(len(json.load(fh)), 1)

    def test_the_command_line_takes_the_session(self):
        with contextlib.redirect_stdout(io.StringIO()):
            host.main(["call", "notes.create", "--args", '{"title": "Uno"}', "--session", "s1"])
            self.assertEqual(self.audit()[-1]["session"], "s1")
            os.environ["FALKEN_SESSION"] = "s2"
            try:
                host.main(["call", "notes.create", "--args", '{"title": "Dos"}'])
            finally:
                del os.environ["FALKEN_SESSION"]
        self.assertEqual(self.audit()[-1]["session"], "s2")
        self.assertIsNone(host.call("notes.create", {"title": "Tres"}) and self.audit()[-1]["session"])

    def test_a_change_made_by_hand_is_not_lost_by_an_undo(self):
        self.good("notes.create", title="A", text="uno")
        self.good("notes.add", note="a", text="dos")
        self.write("a", "# A\n\nescrito a mano\n")
        self.assertTrue(host.undo("notes").ok)
        self.assertEqual(self.text("a"), "# A\n\nuno\n")
        kept = os.path.join(self.env["NOTES_DIR"], ".versions", "a")
        versions = []
        for f in os.listdir(kept):
            with open(os.path.join(kept, f), encoding="utf-8") as fh:
                versions.append(fh.read())
        self.assertIn("# A\n\nescrito a mano\n", versions)

    def versions(self, note_id="a"):
        return sorted(os.listdir(os.path.join(self.env["NOTES_DIR"], ".versions", note_id)))

    def with_limits(self, **limits):
        old = {k: getattr(notes_app, k) for k in limits}
        for k, v in limits.items():
            setattr(notes_app, k, v)
        self.addCleanup(lambda: [setattr(notes_app, k, v) for k, v in old.items()])
        os.environ["NOTES_DIR"] = self.env["NOTES_DIR"]

    def old_versions(self, n, year=2020):
        folder = os.path.join(self.env["NOTES_DIR"], ".versions", "a")
        os.makedirs(folder, exist_ok=True)
        for k in range(n):
            with open(os.path.join(folder, f"{year}0101-0000{k:02d}-00.md"), "w") as fh:
                fh.write("old")

    def test_only_so_many_old_versions_are_kept(self):
        self.good("notes.create", title="A", text="x")
        self.with_limits(MAX_VERSIONS=3)
        self.old_versions(5)
        notes_app.keep_version("a")
        names = self.versions()
        self.assertEqual(len(names), 3)  # the newest 2 old ones and the one just made
        self.assertEqual(names[0], "20200101-000003-00.md")

    def test_a_version_of_the_last_week_is_never_cut(self):
        self.good("notes.create", title="A", text="x")
        self.with_limits(MAX_VERSIONS=3)
        for _ in range(6):
            notes_app.keep_version("a")
        self.assertEqual(len(self.versions()), 6)  # all are from now: past the limit, and kept
        self.old_versions(2)
        notes_app.keep_version("a")
        self.assertEqual(len(self.versions()), 7)  # the old ones go first, the recent stay
        self.assertTrue(all(not n.startswith("2020") for n in self.versions()))

    def test_a_note_never_has_more_than_the_ceiling_of_versions(self):
        self.good("notes.create", title="A", text="x")
        self.with_limits(CEILING=5)
        for _ in range(8):
            notes_app.keep_version("a")
        names = self.versions()
        self.assertEqual(len(names), 5)
        self.assertEqual(names, sorted(names))  # the oldest were the ones dropped


class ViewTest(Sandbox):
    def test_without_a_screen_the_agent_is_told(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.call("notes.show", note="compra")
        self.assertEqual(r.code, "NO_VIEW")
        self.assertIn("in words", r.hint)

    def test_the_view_is_a_document_with_the_same_numbers_as_get(self):
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = host.call("notes.show", {"note": "la compra"}, views=False)
        self.assertEqual(r.view["kind"], "document")
        self.assertEqual(r.view["title"], "Compra")
        self.assertEqual({p["ref"]: p["text"] for p in r.view["parts"]},
                         bare(self.good("notes.get", note="compra").data["parts"]))
        self.assertEqual(r.data, self.good("notes.get", note="compra").data)  # the agent never has to guess it
        r = host.call("notes.browse", {}, views=False)
        self.assertEqual(r.view["kind"], "list")
        self.assertEqual(r.view["items"][0]["choose"], {"call": "show", "args": {"note": "compra"}})
        # With no note, show puts all of them on the screen and says how to go on to one
        for args in ({}, {"note": " "}):
            r = host.call("notes.show", args, views=False)
            self.assertEqual(r.view["kind"], "list")
            self.assertEqual(r.data, {"notes": [{"id": "compra", "title": "Compra"}], "total": 1})
            self.assertIn("notes.show with its id", r.hint)

    def test_find_is_the_search_and_list_takes_no_words(self):
        self.good("notes.create", title="Coche", text="Matrícula 4821 KLM")
        self.good("notes.create", title="Compra", text=SHOPPING)
        r = self.good("notes.find", words="la matrícula del coche")
        self.assertEqual([n["id"] for n in r.data["notes"]], ["coche"])
        self.assertEqual(bare(r.data["notes"][0]["found"]), {"1": "Matrícula 4821 KLM"})
        self.assertEqual(self.call("notes.find").code, "BAD_ARGS")
        tools = {t["name"]: t for t in host.describe_app("notes")["tools"]}
        self.assertEqual(list(tools["list"]["inputSchema"]["properties"]), ["offset"])
        self.assertEqual(tools["find"]["inputSchema"]["required"], ["words"])

    def test_a_list_says_what_can_be_done_with_a_note(self):
        self.assertIsNone(self.good("notes.list").hint)
        self.good("notes.create", title="Compra", text=SHOPPING)
        for r in (self.good("notes.list"), self.good("notes.find", words="leche")):
            self.assertIn("notes.get", r.hint)
            self.assertIn("notes.show with its id", r.hint)

    def test_showing_opens_a_window_and_the_agent_gets_what_the_note_says(self):
        os.environ["FALKEN_VIEW_CMD"] = json.dumps([sys.executable, "-c", FAKE_VIEW, "{app}"])
        self.good("notes.create", title="Compra", text=SHOPPING)
        self.assertFalse(host.view_alive("notes"))
        r = self.good("notes.show", note="compra")
        self.assertIsNone(r.view)  # the document is for the window; the agent gets what the note says
        self.assertEqual(len(r.data["parts"]), 5)
        self.assertIn("no need to read it out", r.hint)
        self.assertTrue(host.view_alive("notes"))
        self.assertEqual(host.read_view_request("notes"), {"call": "show", "args": {"note": "compra"}})
        # Asking for something else re-uses the open window
        self.good("notes.browse")
        self.assertEqual(host.read_view_request("notes"), {"call": "browse", "args": {}})
        r = host.hide("notes")
        self.assertEqual(r.data, {"closed": True})
        deadline = time.time() + 3
        while host.view_alive("notes") and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(host.view_alive("notes"))
        self.assertEqual(host.hide("notes").data, {"closed": False})

    def test_a_window_that_does_not_come_up_is_reported(self):
        os.environ["FALKEN_VIEW_CMD"] = json.dumps(["true"])
        old, host.VIEW_WAIT = host.VIEW_WAIT, 0.3
        try:
            self.good("notes.create", title="Compra")
            self.assertEqual(self.call("notes.show", note="compra").code, "NO_VIEW")
        finally:
            host.VIEW_WAIT = old


class PartsTest(unittest.TestCase):
    """The cutting of a note's text into parts, and putting it back."""

    def test_split_and_join_give_the_text_back(self):
        for text in (SHOPPING, "# T\ntexto\nmas\n\n1. uno\n2. dos\n   sigue\n\n```\ncode\n\nmore\n```\nfin",
                     "- a\n\n- b\n\n\n- c", "solo", "> cita\n> más\n\n| a | b |\n|---|---|\n| 1 | 2 |",
                     "- uno\n  - dentro\n  - otro\n- dos", "Título\n======\n\ntexto"):
            parts, gaps = notes_app.split_parts(text)
            self.assertEqual(notes_app.join_parts(parts, gaps), text)
            self.assertEqual(len(gaps), len(parts) - 1)

    def test_what_a_part_is(self):
        split = lambda text: notes_app.split_parts(text)[0]  # noqa: E731
        self.assertEqual(split("# T\ntexto\nmas"), ["# T", "texto\nmas"])
        self.assertEqual(split("- uno\n  sigue\n- dos"), ["- uno\n  sigue", "- dos"])
        self.assertEqual(split("- uno\n  - dentro\n- dos"), ["- uno", "  - dentro", "- dos"])
        self.assertEqual(split("```\na\n\nb\n```\nfin"), ["```\na\n\nb\n```", "fin"])
        self.assertEqual(split("Nací en\n1987. Buen año"), ["Nací en\n1987. Buen año"])
        self.assertEqual(split("Lista:\n1. uno\n2. dos"), ["Lista:", "1. uno", "2. dos"])
        self.assertEqual(split("**negrita** al empezar\n-5 grados\n1.5 litros"),
                         ["**negrita** al empezar\n-5 grados\n1.5 litros"])
        self.assertEqual(split(""), [])
        self.assertEqual(split("\n\n  \n"), [])

    def test_part_numbers(self):
        self.assertEqual(notes_app.part_numbers("3", 5), [3])
        self.assertEqual(notes_app.part_numbers("2-4", 5), [2, 3, 4])
        self.assertEqual(notes_app.part_numbers("4, 2,2", 5), [2, 4])
        for bad in ("0", "6", "4-2", "a", "", "1-", "-1"):
            self.assertIsNone(notes_app.part_numbers(bad, 5), bad)


# A small application of its own, to try what the host does with a capability's meta
STUB = (
    "import os, sys\n"
    "from falken.app import App\n"
    "from falken.result import ok\n"
    "app = App('stub', '0.0.1')\n"
    "def log(what):\n"
    "    with open(os.environ['STUB_OUT'], 'a') as fh:\n"
    "        fh.write(what + '\\n')\n"
    "    return ok({'did': what})\n"
    "@app.capability(risk='modify', confirm=True, description='x', params={'w': {'type': 'string'}}, required=['w'],\n"
    "                preview=lambda w: ok({'will': 'do ' + w}))\n"
    "def asks(w):\n"
    "    return log('asks ' + w)\n"
    "@app.capability(risk='modify', description='x', params={'w': {'type': 'string'}}, required=['w'])\n"
    "def plain(w):\n"
    "    return log('plain ' + w)\n"
    "@app.capability(risk='delete', description='x', params={'w': {'type': 'string'}}, required=['w'],\n"
    "                preview=lambda w: ok({'will': 'drop ' + w.upper(), 'args': {'w': w.upper()}}))\n"
    "def drop(w):\n"
    "    return log('drop ' + w)\n"
    "if __name__ == '__main__':\n"
    "    app.run()\n")


class StubTest(Sandbox):
    def setUp(self):
        super().setUp()
        self.apps = os.path.join(self.tmp.name, "stubapps")
        os.makedirs(self.apps)
        with open(os.path.join(self.apps, "stub.py"), "w") as fh:
            fh.write(STUB)
        with open(os.path.join(self.apps, "stub.json"), "w") as fh:
            json.dump({"name": "stub", "command": [sys.executable, "{dir}/stub.py"]}, fh)
        self.out = os.path.join(self.tmp.name, "stub.out")
        self.extra = {"FALKEN_APPS": self.apps + os.pathsep + os.path.join(ROOT, "apps"), "STUB_OUT": self.out}
        self.old.update({k: os.environ.get(k) for k in self.extra})
        os.environ.update(self.extra)

    def done(self):
        try:
            with open(self.out) as fh:
                return fh.read().split("\n")[:-1]
        except OSError:
            return []

    def test_a_capability_can_ask_whatever_its_risk(self):
        tools = {t["name"]: t for t in host.describe_app("stub")["tools"]}
        self.assertIs(tools["asks"]["_meta"]["falken/confirm"], True)
        self.assertNotIn("falken/confirm", tools["plain"]["_meta"])

    def test_a_capability_can_declare_that_its_answers_carry_an_undo(self):
        tools = {t["name"]: t for t in host.describe_app("notes")["tools"]}
        self.assertIs(tools["rename"]["_meta"]["falken/undo"], True)
        self.assertNotIn("falken/undo", tools["get"]["_meta"])
        r = self.call("stub.plain", w="a")
        self.assertTrue(r.ok)
        r = self.call("stub.asks", w="a")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data, {"will": "do a"})
        self.assertEqual(self.done(), ["plain a"])  # the one that asks has not run
        self.good("stub.asks", r.confirm, w="a")
        self.assertEqual(self.done(), ["plain a", "asks a"])
        asked = [e for e in self.audit() if e["event"] == "confirmation_requested"]
        self.assertEqual(asked[0]["risk"], "modify")  # the risk is still what it is

    def test_what_the_preview_fixes_is_what_runs(self):
        r = self.call("stub.drop", w="a")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertEqual(r.data, {"will": "drop A"})  # the args are for the host, not for the question
        r2 = self.call("stub.drop", r.confirm, w="b")  # other words than the ask: refused
        self.assertEqual(r2.code, "CONFIRM_INVALID")
        r = self.call("stub.drop", w="a")
        self.good("stub.drop", r.confirm, w="a")
        self.assertEqual(self.done(), ["drop A"])
        done = [e for e in self.audit() if e["event"] == "call"][-1]
        self.assertEqual(done["args"], {"w": "A"})  # the log says what ran

    def test_a_confirmed_delete_is_for_the_note_that_was_shown(self):
        self.good("notes.create", title="Trip to Rome", text="x")
        r = self.call("notes.delete", note="trip note")
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.good("notes.create", title="Trip to Paris", text="y")  # the same words now match two notes
        self.good("notes.delete", r.confirm, note="trip note")
        self.assertFalse(os.path.exists(os.path.join(self.env["NOTES_DIR"], "trip-to-rome.md")))
        self.assertTrue(os.path.exists(os.path.join(self.env["NOTES_DIR"], "trip-to-paris.md")))


class MatchTest(unittest.TestCase):
    def test_matches(self):
        self.assertTrue(host.matches({"ok": True, "data": {"a": 1, "b": 2}}, {"data": {"a": 1}}))
        self.assertFalse(host.matches({"ok": True}, {"ok": False}))
        self.assertTrue(host.matches({"body": "hola mundo"}, {"body": {"$contains": "mundo"}}))
        self.assertFalse(host.matches({"body": None}, {"body": {"$contains": "x"}}))


if __name__ == "__main__":
    unittest.main()
