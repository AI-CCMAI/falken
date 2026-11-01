"""Pruebas de extremo a extremo: anfitrión + aplicación Notas, por MCP real.

    python3 -m unittest discover -s tests
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "reference", "python"))

from falken import host, mcp  # noqa: E402


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.env = {"NOTES_DIR": os.path.join(t, "Notes"), "FALKEN_APPS": os.path.join(ROOT, "apps"),
                    "FALKEN_AUDIT": os.path.join(t, "audit.jsonl"),
                    "FALKEN_STATE": os.path.join(t, "state")}
        self.old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)

    def tearDown(self):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def call(self, target, token=None, **args):
        return host.call(target, args, token, request="test")

    def audit(self):
        with open(self.env["FALKEN_AUDIT"]) as fh:
            return [json.loads(line) for line in fh]

    # --- MCP --------------------------------------------------------------

    def test_tools_carry_mcp_annotations_and_falken_meta(self):
        client = host.connect(host.load_manifests()["notes"])
        try:
            self.assertEqual(client.server_info["name"], "notes")
            self.assertEqual(client.protocol_version, mcp.LATEST)
            tools = {t["name"]: t for t in client.list_tools()}
        finally:
            client.close()
        self.assertEqual(set(tools), {"list", "get", "create", "append", "update", "delete", "restore"})
        self.assertTrue(tools["get"]["annotations"]["readOnlyHint"])
        self.assertTrue(tools["delete"]["annotations"]["destructiveHint"])
        self.assertEqual(tools["delete"]["_meta"]["falken/risk"], "delete")
        self.assertTrue(tools["delete"]["_meta"]["falken/preview"])
        for t in tools.values():
            self.assertIn("falken/risk", t["_meta"])

    def test_bad_args(self):
        r = self.call("notes.get")
        self.assertEqual(r.code, "BAD_ARGS")
        r = self.call("notes.get", id=3)
        self.assertEqual(r.code, "BAD_ARGS")

    # --- Ciclo completo -------------------------------------------------------

    def test_create_is_verified_and_stored_as_markdown(self):
        r = self.call("notes.create", title="Lista de la compra", body="- pan")
        self.assertTrue(r.ok, r.as_dict())
        self.assertIs(r.verified, True)
        self.assertEqual(r.data["id"], "lista-de-la-compra")
        with open(os.path.join(self.env["NOTES_DIR"], "lista-de-la-compra.md")) as fh:
            self.assertEqual(fh.read(), "# Lista de la compra\n\n- pan\n")
        self.assertEqual(r.undo, {"call": "delete", "args": {"id": "lista-de-la-compra"}})

    def test_append_list_search(self):
        self.call("notes.create", title="Compra")
        self.call("notes.create", title="Ideas", body="un estándar para apps")
        r = self.call("notes.append", id="compra", text="- leche")
        self.assertTrue(r.ok and r.verified)
        r = self.call("notes.list", query="ESTÁNDAR")
        self.assertEqual([n["id"] for n in r.data["notes"]], ["ideas"])
        self.assertEqual(self.call("notes.list").data["total"], 2)
        self.assertIn("leche", self.call("notes.get", id="compra").data["body"])

    def test_notes_written_outside_the_app_are_visible(self):
        os.makedirs(self.env["NOTES_DIR"])
        with open(os.path.join(self.env["NOTES_DIR"], "Diario.md"), "w") as fh:
            fh.write("sin título\n")
        r = self.call("notes.get", id="Diario")
        self.assertEqual(r.data["title"], "Diario")

    def test_delete_needs_confirmation_then_runs_verified_and_undoes(self):
        self.call("notes.create", title="Borrar esto")
        r = self.call("notes.delete", id="borrar-esto")
        self.assertFalse(r.ok)
        self.assertEqual(r.code, "CONFIRM_REQUIRED")
        self.assertIn("Borrar esto", r.data["will"])
        token = r.confirm
        self.assertTrue(os.path.exists(os.path.join(self.env["NOTES_DIR"], "borrar-esto.md")))

        # Un token no sirve para otros argumentos ni para otra capacidad
        self.assertEqual(self.call("notes.delete", token, id="otra").code, "CONFIRM_INVALID")

        token = self.call("notes.delete", id="borrar-esto").confirm
        r = self.call("notes.delete", token, id="borrar-esto")
        self.assertTrue(r.ok, r.as_dict())
        self.assertIs(r.verified, True)
        self.assertEqual(self.call("notes.get", id="borrar-esto").code, "NOT_FOUND")

        # El token es de un solo uso
        self.call("notes.create", title="Borrar esto")
        self.assertEqual(self.call("notes.delete", token, id="borrar-esto").code,
                         "CONFIRM_INVALID")
        self.call("notes.delete", self.call("notes.delete", id="borrar-esto").confirm, id="borrar-esto")

        # Deshacer con lo que quedó en el registro
        undo = [e for e in self.audit() if e.get("undo") and e["capability"] == "delete"][0]["undo"]
        r = self.call("notes." + undo["call"], **undo["args"])
        self.assertTrue(r.ok and r.verified, r.as_dict())

    def test_preview_of_missing_note_fails_without_token(self):
        r = self.call("notes.delete", id="no-existe")
        self.assertEqual(r.code, "NOT_FOUND")
        self.assertIsNone(r.confirm)

    def test_path_traversal_is_rejected(self):
        self.assertEqual(self.call("notes.get", id="../../etc/passwd").code, "NOT_FOUND")

    def test_audit_log(self):
        self.call("notes.create", title="A")
        self.call("notes.delete", id="a")
        entries = self.audit()
        self.assertEqual([e["event"] for e in entries], ["call", "confirmation_requested"])
        self.assertEqual(entries[0]["request"], "test")
        self.assertIs(entries[0]["verified"], True)
        self.assertIn("notes.create", host.describe(entries[0]))

    # --- CLI ---------------------------------------------------------------------

    def test_cli_contract(self):
        out = subprocess.run([os.path.join(ROOT, "bin", "falken-host"), "call", "notes.create",
                              "--args", '{"title": "Desde la CLI"}'],
                             capture_output=True, text=True, env={**os.environ})
        self.assertEqual(out.returncode, 0, out.stderr)
        d = json.loads(out.stdout)
        self.assertEqual({"ok", "code", "data", "hint", "confirm"} - set(d), set())
        self.assertTrue(d["verified"])
        self.assertEqual(d["say"], "Note 'Desde la CLI' created.")


class MatchTest(unittest.TestCase):
    def test_matches(self):
        self.assertTrue(host.matches({"ok": True, "data": {"a": 1, "b": 2}}, {"data": {"a": 1}}))
        self.assertFalse(host.matches({"ok": True}, {"ok": False}))
        self.assertTrue(host.matches({"body": "hola mundo"}, {"body": {"$contains": "mundo"}}))
        self.assertFalse(host.matches({"body": None}, {"body": {"$contains": "x"}}))


if __name__ == "__main__":
    unittest.main()
