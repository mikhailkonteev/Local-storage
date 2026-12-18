import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import main
from storage import Storage
from storage.network import Client, Server, change_access, serve


class TestFeatures(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "data.kv")
        Storage.create(self.path)
        with Storage(self.path) as db:
            db.set("Имя", "Миша")
            db.set("имя2", "МИША")
            db.set("city", "Москва")

    def command(self, *args, status=0):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main.main(args)
        self.assertEqual(code, status, err.getvalue())
        return (out if not status else err).getvalue().strip()

    def test_keys_and_prefix(self):
        with Storage(self.path) as db:
            db.delete("city")
            db.set("имя2", 10)
            self.assertCountEqual(db.keys(), ["Имя", "имя2"])
            self.assertEqual(list(db.prefix("И")), [("Имя", "Миша")])
            self.assertEqual(dict(db.prefix("ИМ", True)),
                             {"Имя": "Миша", "имя2": 10})
            self.assertEqual(dict(db.prefix("")), dict(db.items()))
            self.assertEqual(list(db.prefix("x")), [])

    def test_get_ignore_case(self):
        with Storage(self.path) as db:
            self.assertEqual(db.get("ИМЯ", True), "Миша")
            with self.assertRaises(KeyError):
                db.get("ИМЯ")
            with self.assertRaises(KeyError):
                db.get("нет", True)
            db.set("имя", "Другое")
            with self.assertRaises(ValueError):
                db.get("ИМЯ", True)
            self.assertEqual(db.get("Имя"), "Миша")

    def test_find_typed_values(self):
        with Storage(self.path) as db:
            db.set("a", True)
            db.set("b", 1)
            db.set("c", {"x": ["ЁЖ", 1]})
            db.set("d", None)
            self.assertEqual(list(db.find(True)), [("a", True)])
            self.assertEqual(list(db.find(None)), [("d", None)])
            self.assertEqual(list(db.find({"x": ["ёж", True]}, True)), [])
            found = dict(db.find({"x": ["ёж", 1]}, True))
            self.assertEqual(found, {"c": {"x": ["ЁЖ", 1]}})
            self.assertEqual(list(db.find("Миш")), [])

    def test_search_commands(self):
        self.assertEqual(self.command("get", self.path, "имя", "-i"), "Миша")
        text = self.command("prefix", self.path, "Ц")
        self.assertEqual(text, "")
        text = self.command("find", self.path, "миша", "-i")
        self.assertEqual(len(text.splitlines()), 2)
        self.command("set", self.path, "code", "123", "--text")
        text = self.command("find", self.path, "123", "--text")
        self.assertEqual(json.loads(text), ["code", "123"])

    def test_memory_limit(self):
        # Лимит применяем в отдельном процессе, чтобы не ограничить pytest.
        def launch(size, *args):
            return subprocess.run(
                [sys.executable, main.__file__, "--memory", str(size), *args],
                capture_output=True, encoding="utf-8"
            )

        self.assertEqual(launch(128, "get", self.path, "Имя").stdout.strip(),
                         "Миша")
        self.assertNotEqual(launch(0, "list", self.path).returncode, 0)
        source = Path(self.path).with_suffix(".jsonl")
        with source.open("wb") as file:
            file.write(b'["big","')
            for _ in range(24):
                file.write(b'x' * 1024 * 1024)
            file.write(b'"]')
        result = launch(48, "load", self.path, str(source))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("памяти", result.stderr)
        with Storage(self.path) as db:
            self.assertEqual(db.count, 3)

    def start_server(self):
        token = self.command("grant", self.path, "guest", "read")
        server = Server(self.path, port=0)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.url = "tcp://127.0.0.1:" + str(server.server_address[1])
        return token

    def test_network_search(self):
        token = self.start_server()
        with patch.dict(os.environ, KV_TOKEN=token):
            self.assertEqual(self.command("get", self.url, "CITY", "-i"),
                             "Москва")
            for cmd in ("keys", "list"):
                out = self.command(cmd, self.url)
                self.assertEqual(len(out.splitlines()), 3)
            for cmd, text in [("prefix", "И"), ("find", "миша")]:
                out = self.command(cmd, self.url, text, "-i")
                self.assertEqual(len(out.splitlines()), 2)

    def test_network_rights(self):
        token = self.start_server()
        with patch.dict(os.environ, KV_TOKEN=token):
            for cmd in [["set", self.url, "x", "1"],
                        ["delete", self.url, "city"]]:
                self.assertIn("прав", self.command(*cmd, status=1))
        writer = change_access(self.path, "user", "write")
        with patch.dict(os.environ, KV_TOKEN=writer):
            self.command("set", self.url, "x", "10", "y", "2")
            self.assertEqual(self.command("get", self.url, "x"), "10")
            self.command("delete", self.url, "x")
            self.assertIn("не найден", self.command("get", self.url, "x",
                                                    status=1))
        with Storage(self.path) as db:
            self.assertEqual(db.get("y"), 2)
            self.assertEqual(db.get("city"), "Москва")

    def test_token_rotation_and_revocation(self):
        old = self.start_server()
        token = change_access(self.path, "guest", "write")
        for invalid in [old, "wrong", ""]:
            with self.assertRaisesRegex(ValueError, "токен"):
                list(Client(self.url, invalid).query("keys"))
        self.command("revoke", self.path, "guest")
        with self.assertRaisesRegex(ValueError, "токен"):
            list(Client(self.url, token).query("keys"))
        with self.assertRaises(ValueError):
            change_access(self.path, "unknown")

    def test_network_load_and_persistent_rights(self):
        token = self.start_server()
        source = Path(self.path).with_suffix(".jsonl")
        source.write_text('["x", 10]\n["y", 20]\n', encoding="utf-8")
        with patch.dict(os.environ, KV_TOKEN=token):
            self.command("load", self.url, str(source), status=1)
        writer = change_access(self.path, "writer", "write")
        with patch.dict(os.environ, KV_TOKEN=writer):
            self.command("load", self.url, str(source))
        with Storage(self.path) as db:
            self.assertEqual(db.get("x"), 10)
            self.assertEqual(db.get("y"), 20)
        access = Path(self.path + ".access.json").read_text(encoding="utf8")
        self.assertNotIn(writer, access)
        self.assertNotIn(token, access)

    def test_network_validation(self):
        with self.assertRaises(ValueError):
            Server(self.path, port=0)
        with self.assertRaises(ValueError):
            Server(self.path, "0.0.0.0", 0)
        with self.assertRaises(ValueError):
            Client("tcp://example.org", "x")
        with self.assertRaises(ValueError):
            serve(self.path, "127.0.0.1", 0, "cert", None)
        self.start_server()
        with socket.create_connection(("127.0.0.1",
                                       int(self.url.split(":")[-1]))) as s:
            s.sendall(b'{}\n')
            self.assertEqual(json.loads(s.recv(1024))[0], "error")
        client = Client(self.url, "invalid")
        with self.assertRaisesRegex(ValueError, "МиБ"):
            list(client.query("set", "big", "x" * 1100000))
