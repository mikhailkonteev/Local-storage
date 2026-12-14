"""Файловая хеш-таблица с цепочками для разрешения коллизий."""

import json
import os
import struct
import tempfile
import zlib
from pathlib import Path


MAGIC = b"LOCALKV1"
HEADER = struct.Struct("<8sQQQ")  # метка, число ячеек, число ключей, объём старых записей
ADDRESS = struct.Struct("<Q")     # смещение от начала файла
RECORD = struct.Struct("<QII")    # адрес следующей записи, длины ключа и значения
INITIAL_SIZE = 64


def _read(file, size):
    data = file.read(size)
    if len(data) != size:
        raise ValueError("Файл хранилища повреждён")
    return data


def _initialize(file, size, count=0):
    file.write(HEADER.pack(MAGIC, size, count, 0))
    file.truncate(HEADER.size + ADDRESS.size * size)


def _cell(key, size):
    # CRC32 одного и того же ключа сохраняется между запусками.
    index = zlib.crc32(key) % size
    return HEADER.size + index * ADDRESS.size


def _first_address(file, cell):
    file.seek(cell)
    return ADDRESS.unpack(_read(file, ADDRESS.size))[0]


def _append(file, link, next_address, key, data):
    """Записать пару в конец файла и обновить ссылку на неё."""
    address = file.seek(0, os.SEEK_END)
    file.write(RECORD.pack(next_address, len(key), len(data)))
    file.write(key)
    file.write(data)
    file.seek(link)
    file.write(ADDRESS.pack(address))


class Storage:
    """Хранилище пар со строковыми ключами в одном файле."""

    def __init__(self, path):
        self.path = Path(path)

    @staticmethod
    def create(path):
        """Создать новый файл. Если он уже есть, возникнет FileExistsError."""
        with open(path, "xb") as file:
            _initialize(file, INITIAL_SIZE)

    def __enter__(self):
        self._open()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.file.close()

    def _open(self):
        self.file = self.path.open("r+b")
        try:
            magic, self.size, self.count, self.waste = HEADER.unpack(
                _read(self.file, HEADER.size)
            )
            length = self.file.seek(0, os.SEEK_END)
            data_start = HEADER.size + self.size * ADDRESS.size
            if magic != MAGIC or not self.size or length < data_start:
                raise ValueError("Неверный формат хранилища")
        except Exception:
            self.file.close()
            raise

    def _chain(self, cell):
        """Обойти цепочку, оставляя курсор в начале каждого значения."""
        address = _first_address(self.file, cell)
        for _ in range(self.count):
            if not address:
                return
            self.file.seek(address)
            next_address, key_len, value_len = RECORD.unpack(_read(self.file, RECORD.size))
            key = _read(self.file, key_len)
            yield address, next_address, key, value_len
            address = next_address
        if address:
            raise ValueError("Повреждена цепочка записей")

    def _find(self, key):
        """Ссылка на запись хранится в ячейке или в начале предыдущей записи."""
        link = _cell(key, self.size)
        for address, next_address, stored_key, length in self._chain(link):
            if stored_key == key:
                return link, next_address, length
            link = address
        return link, 0, None

    def get(self, key):
        """Получить значение или вызвать KeyError, если ключа нет."""
        _, _, length = self._find(key.encode("utf-8"))
        if length is None:
            raise KeyError(key)
        return json.loads(_read(self.file, length))

    def set(self, key, value):
        """Добавить ключ или заменить его значение."""
        key = key.encode("utf-8")
        data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        if len(key) >= 2**32 or len(data) >= 2**32:
            raise ValueError("Ключ или значение занимает 4 ГиБ или больше")
        link, next_address, old_length = self._find(key)
        _append(self.file, link, next_address, key, data)

        if old_length is None:
            self.count += 1
        else:
            self.waste += RECORD.size + len(key) + old_length
        self._save()

    def delete(self, key):
        """Перенаправить ссылку на следующую запись в цепочке."""
        encoded = key.encode("utf-8")
        link, next_address, length = self._find(encoded)
        if length is None:
            raise KeyError(key)
        self.file.seek(link)
        self.file.write(ADDRESS.pack(next_address))
        self.count -= 1
        self.waste += RECORD.size + len(encoded) + length
        self._save()

    def _records(self):
        for index in range(self.size):
            cell = HEADER.size + index * ADDRESS.size
            for _, _, key, length in self._chain(cell):
                yield key, _read(self.file, length)

    def items(self):
        """Прочитать все пары по одной."""
        for key, data in self._records():
            yield key.decode("utf-8"), json.loads(data)

    def _save(self):
        self.file.seek(0)
        self.file.write(HEADER.pack(MAGIC, self.size, self.count, self.waste))
        self.file.flush()
        if self.count > 2 * self.size:
            self._rebuild(self.size * 2)
        elif self.size > INITIAL_SIZE and self.count < self.size // 4:
            self._rebuild(self.size // 2)
        elif self.waste > 64 * 1024 and self.waste * 2 > self.file.seek(0, os.SEEK_END):
            self._rebuild(self.size)

    def _rebuild(self, size):
        """Скопировать действующие записи в файл с новым индексом."""
        with tempfile.TemporaryDirectory(dir=self.path.parent) as folder:
            path = Path(folder) / "data.kv"
            with path.open("w+b") as file:
                _initialize(file, size, self.count)
                for key, data in self._records():
                    # Ключи уже уникальны, можно сразу вставлять в начало цепочки.
                    cell = _cell(key, size)
                    first = _first_address(file, cell)
                    _append(file, cell, first, key, data)
            self.file.close()
            path.replace(self.path)
            self._open()
