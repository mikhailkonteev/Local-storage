import io
import json
import subprocess
import sys
import tempfile
import tracemalloc
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import main
from storage import Storage


class CommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "моя база.kv")
        self.source = Path(folder.name) / "pairs.jsonl"

    def command(self, name, *args, status=0):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main.main([name, self.path, *args])
        self.assertEqual(code, status, err.getvalue())
        if status:
            self.assertNotIn("Traceback", err.getvalue())
            return err.getvalue()
        self.assertEqual(err.getvalue(), "")
        return out.getvalue()

    def test_batch_and_types(self):
        self.command("create")
        self.command(
            "set", "имя", "Анна", "age", "20", "flag", "true", "x", "null"
        )
        self.command("set", "number", "1.5", "age", "21")
        self.assertEqual(self.command("get", "имя"), "Анна\n")
        self.assertEqual(self.command("get", "flag"), "true\n")
        pairs = self.command("list").splitlines()
        result = dict(json.loads(line) for line in pairs)
        self.assertEqual(result, {
            "имя": "Анна", "age": 21, "flag": True, "x": None, "number": 1.5
        })

    def test_force_text(self):
        self.command("create")
        self.command("set", "code", "123", "word", "false", "--text")
        with Storage(self.path) as db:
            self.assertEqual(db.get("code"), "123")
            self.assertEqual(db.get("word"), "false")

    def test_delete(self):
        self.command("create")
        self.command("set", "x", "123")
        self.command("delete", "x")
        self.assertIn("Ключ не найден", self.command("get", "x", status=1))
        self.assertIn("Ключ не найден", self.command("delete", "x", status=1))

    def test_unpaired_key(self):
        self.command("create")
        self.assertIn("значение", self.command("set", "x", "1", "y", status=1))
        self.assertEqual(self.command("list"), "")

    def test_file_errors(self):
        self.assertIn("Файл не найден", self.command("list", status=1))
        self.command("create")
        self.assertIn("уже существует", self.command("create", status=1))
        Path(self.path).write_bytes(b"")
        self.assertIn("повреждён", self.command("list", status=1))

    def test_import_and_export(self):
        self.command("create")
        self.command("set", "x", "[1, 2]", "y", '{"имя": "Лена"}')
        self.source.write_text(self.command("list"), encoding="utf-8-sig")
        self.path += ".copy"
        self.command("create")
        self.command("load", str(self.source))
        with Storage(self.path) as db:
            self.assertEqual(db.get("x"), [1, 2])
            self.assertEqual(db.get("y"), {"имя": "Лена"})

    def test_import_error_shows_line_number(self):
        self.command("create")
        for bad in ("invalid", "123", "[1, 2]", '["x"]'):
            with self.subTest(bad=bad):
                self.source.write_text(
                    '["ключ", 10]\n' + bad, encoding="utf-8"
                )
                error = self.command("load", str(self.source), status=1)
                self.assertIn("Строка 2", error)
                self.assertEqual(self.command("get", "ключ"), "10\n")

    def test_streaming_import(self):
        self.command("create")
        # Импорт файла на 8 МиБ должен уложиться в 4 МиБ памяти.
        value = "x" * 8192
        with self.source.open("w", encoding="utf-8") as file:
            for i in range(1024):
                print(json.dumps([str(i), value]), file=file)
        tracemalloc.start()
        try:
            self.command("load", str(self.source))
            with Storage(self.path) as db:
                self.assertEqual(db.get("1023"), value)
                self.assertEqual(sum(1 for _ in db.items()), 1024)
            _, peak = tracemalloc.get_traced_memory()
            self.assertLess(peak, 4 * 1024 * 1024)
        finally:
            tracemalloc.stop()

    def test_restart_in_separate_process(self):
        def launch(*args):
            return subprocess.run(
                [sys.executable, "-X", "utf8", main.__file__, *args],
                capture_output=True, encoding="utf-8", check=True
            ).stdout

        self.assertIn("create", launch("--help"))
        launch("create", self.path)
        launch("set", self.path, "имя", "Алексей", "город", "Санкт-Петербург")
        self.assertEqual(
            launch("get", self.path, "город"), "Санкт-Петербург\n"
        )
