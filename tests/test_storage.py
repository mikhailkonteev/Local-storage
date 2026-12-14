import random
import tempfile
import unittest
import zlib
from pathlib import Path

from storage import Storage
from storage.store import ADDRESS, INITIAL_SIZE


class StorageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "данные.kv"
        Storage.create(self.path)

    def test_empty_storage(self):
        with Storage(self.path) as db:
            self.assertEqual(list(db.items()), [])
            with self.assertRaises(KeyError):
                db.get("missing")
            with self.assertRaises(KeyError):
                db.delete("missing")

    def test_create_never_overwrites(self):
        with Storage(self.path) as db:
            db.set("name", "Алексей")
        with self.assertRaises(FileExistsError):
            Storage.create(self.path)
        with Storage(self.path) as db:
            self.assertEqual(db.get("name"), "Алексей")

    def test_types_and_special_characters_survive_restart(self):
        pairs = {
            "": "",
            "число": -123,
            "цена": 12.5,
            "да": True,
            "нет": False,
            "ничего": None,
            "город с пробелами": "Нижний Новгород",
            "строка\n\0🙂": "123\n\t\0",
            "список": [1, "два", None],
            "словарь": {"a": [1, 2]},
        }
        with Storage(self.path) as db:
            for key, value in pairs.items():
                db.set(key, value)
        with Storage(self.path) as db:
            for key, value in pairs.items():
                with self.subTest(key=key):
                    result = db.get(key)
                    self.assertIs(type(result), type(value))
                    self.assertEqual(result, value)
            self.assertEqual(dict(db.items()), pairs)

    def test_replace_delete_and_reuse(self):
        with Storage(self.path) as db:
            db.set("key", "x")
            db.set("key", "длинная строка")
            db.set("key", 0)
            self.assertEqual(list(db.items()), [("key", 0)])
            db.delete("key")
        with Storage(self.path) as db:
            with self.assertRaises(KeyError):
                db.get("key")
            db.set("key", "снова")
            self.assertEqual(db.count, 1)
            self.assertEqual(db.get("key"), "снова")

    def test_independent_files(self):
        other = self.path.with_name("other.kv")
        Storage.create(other)
        with Storage(self.path) as first, Storage(other) as second:
            first.set("x", 1)
            second.set("x", 2)
            self.assertEqual(first.get("x"), 1)
            first.delete("x")
            self.assertEqual(second.get("x"), 2)

    def test_collisions(self):
        # Все три ключа попадают в нулевую ячейку.
        a, b, c = "37", "49", "162"
        with Storage(self.path) as db:
            for key in (a, b, c):
                self.assertEqual(zlib.crc32(key.encode()) % db.size, 0)
                db.set(key, key)
            db.set(b, 42)
            self.assertEqual(db.get(b), 42)
            db.delete(b)
            self.assertEqual(db.get(c), c)
            self.assertEqual(db.get(a), a)
            db.delete(a)
            self.assertEqual(list(db.items()), [(c, c)])
            db.delete(c)
            self.assertEqual(list(db.items()), [])

    def test_index_grows_and_all_keys_remain_readable(self):
        with Storage(self.path) as db:
            for i in range(1500):
                db.set(str(i), i)
        with Storage(self.path) as db:
            self.assertGreater(db.size, INITIAL_SIZE)
            self.assertEqual(db.count, 1500)
            for i in range(1500):
                self.assertEqual(db.get(str(i)), i)

    def test_old_records_are_reclaimed(self):
        with Storage(self.path) as db:
            db.set("keep", [1, 2])
            db.set("big", "a" * 100000)
            before = self.path.stat().st_size
            db.set("big", "b")
            self.assertLess(self.path.stat().st_size, before)
            self.assertEqual(dict(db.items()), {"keep": [1, 2], "big": "b"})

    def test_index_shrinks_after_deletions(self):
        with Storage(self.path) as db:
            for i in range(300):
                db.set(str(i), i)
            for i in range(299):
                db.delete(str(i))
            self.assertEqual(db.size, INITIAL_SIZE)
            self.assertEqual(list(db.items()), [("299", 299)])

    def test_random_operations_match_dictionary(self):
        rng = random.Random(42)
        expected = {}
        for _ in range(5):
            with Storage(self.path) as db:
                for i in range(400):
                    key = str(rng.randrange(250))
                    if key in expected and rng.random() < 0.4:
                        db.delete(key)
                        del expected[key]
                    else:
                        db.set(key, i)
                        expected[key] = i
                self.assertEqual(db.count, len(expected))
                self.assertEqual(dict(db.items()), expected)

    def test_foreign_file_rejected(self):
        self.path.write_bytes(b"?" * 1024)
        with self.assertRaises(ValueError):
            with Storage(self.path):
                pass

    def test_truncated_record(self):
        with Storage(self.path) as db:
            db.set("x", "value")
        self.path.write_bytes(self.path.read_bytes()[:-1])
        with Storage(self.path) as db:
            with self.assertRaises(ValueError):
                db.get("x")

    def test_cycle_in_damaged_file(self):
        with Storage(self.path) as db:
            address = self.path.stat().st_size
            db.set("x", 1)
        # Подменяем адрес следующей записи адресом самой записи.
        with self.path.open("r+b") as file:
            file.seek(address)
            file.write(ADDRESS.pack(address))
        with Storage(self.path) as db:
            with self.assertRaises(ValueError):
                list(db.items())
