"""Последовательный TCP-сервер для одного хранилища и его клиент."""

import getpass
import hashlib
import json
import os
import secrets
import socket
import socketserver
import ssl
from pathlib import Path
from urllib.parse import urlsplit

from .operations import query
from .store import Storage


MAX_REQUEST = 1024 * 1024
READ_ONLY = {"get", "keys", "list", "find", "prefix"}


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _accounts(path):
    file = Path(str(path) + ".access.json")
    users = {}
    if file.exists():
        users = json.loads(file.read_text(encoding="utf-8"))
    if not isinstance(users, dict) or not all(
        isinstance(entry, list) and len(entry) == 2
        and entry[0] in ("read", "write") and isinstance(entry[1], str)
        and entry[1].isascii() for entry in users.values()
    ):
        raise ValueError("Повреждён файл прав доступа")
    return file, users


def change_access(path, user, role=None):
    """Выдать новый токен или отозвать доступ. Вызывается только локально."""
    if not user.strip():
        raise ValueError("Укажите имя пользователя")
    with Storage(path):
        file, users = _accounts(path)
        token = None
        if role is None:
            if user not in users:
                raise ValueError("Нет такого пользователя")
            del users[user]
        else:
            token = secrets.token_urlsafe(32)
            users[user] = [role, _digest(token)]
        temp = file.with_suffix(".tmp")
        with temp.open("x", encoding="utf-8") as output:
            json.dump(users, output)
        temp.replace(file)
        return token


def _authorize(path, token, action):
    _, users = _accounts(path)
    digest = _digest(token)
    for role, saved in users.values():
        if secrets.compare_digest(saved, digest):
            if role == "write" or (role == "read" and action in READ_ONLY):
                return
            raise PermissionError("Нет прав на изменение данных")
    raise PermissionError("Неверный токен")


def _line(data):
    return (json.dumps(data, ensure_ascii=False) + "\n").encode()


class Handler(socketserver.StreamRequestHandler):
    """Один запрос на соединение. Клиент не передаёт путь к файлу."""

    def handle(self):
        try:
            line = self.rfile.readline(MAX_REQUEST + 1)
            if len(line) > MAX_REQUEST:
                raise ValueError("Запрос больше 1 МиБ")
            request = json.loads(line.decode("utf-8"))
            if not isinstance(request, list) or len(request) != 5:
                raise ValueError("Неверный запрос")
            token, action, key, value, ignore_case = request
            if not isinstance(token, str) or not isinstance(action, str):
                raise ValueError("Неверный запрос")
            path = self.server.path
            _authorize(path, token, action)
            with Storage(path) as db:
                for row in query(db, action, key, value, ignore_case):
                    self.wfile.write(_line(["row", row]))
            self.wfile.write(_line(["end", None]))
            return
        except KeyError:
            message = "Ключ не найден"
        except PermissionError as error:
            message = error.args[0] if not error.errno else "Доступ запрещён"
        except (ValueError, RecursionError, TypeError):
            message = "Неверный запрос или неоднозначный ключ"
        except MemoryError:
            message = "Недостаточно памяти"
        except OSError:
            message = "Ошибка ввода-вывода"
        self.wfile.write(_line(["error", message]))


class Server(socketserver.TCPServer):
    """Обслуживает запросы по очереди, чтобы записи не пересекались."""

    def __init__(self, path, host="127.0.0.1", port=8765, context=None):
        if host != "127.0.0.1" and context is None:
            raise ValueError("Для доступа извне нужны --cert и --keyfile")
        self.path = path
        self.context = context
        with Storage(path):
            if not _accounts(path)[1]:
                raise ValueError("Сначала выдайте токен командой grant")
        super().__init__((host, port), Handler)

    def get_request(self):
        conn, address = super().get_request()
        conn.settimeout(15)
        if self.context:
            conn = self.context.wrap_socket(conn, server_side=True)
        return conn, address

    def handle_error(self, request, client_address):
        # Отключение клиента при выводе длинного списка.
        print("Соединение прервано", flush=True)


def serve(path, host, port, cert, keyfile):
    context = None
    if cert or keyfile:
        if not (cert and keyfile):
            raise ValueError("Укажите и --cert, и --keyfile")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, keyfile)
    with Server(path, host, port, context) as server:
        scheme = "tls" if context else "tcp"
        print(f"{scheme}://{host}:{server.server_address[1]}", flush=True)
        server.serve_forever()


class Client:
    def __init__(self, url, token=None):
        address = urlsplit(url)
        self.host = address.hostname
        self.port = address.port or 8765
        self.context = None
        if not self.host or address.path or address.username:
            raise ValueError("Укажите адрес вида tcp://127.0.0.1:8765")
        if address.scheme == "tls":
            self.context = ssl.create_default_context(
                cafile=os.getenv("KV_CA")
            )
        elif address.scheme != "tcp" or self.host != "127.0.0.1":
            raise ValueError("Для удалённого сервера используйте tls://")
        if token is None:
            token = os.getenv("KV_TOKEN") or getpass.getpass("Токен: ")
        self.token = token

    def query(self, action, key="", value=None, ignore_case=False):
        data = _line([self.token, action, key, value, ignore_case])
        if len(data) > MAX_REQUEST:
            raise ValueError("Запрос больше 1 МиБ")
        conn = socket.create_connection((self.host, self.port), timeout=30)
        if self.context:
            conn = self.context.wrap_socket(conn, server_hostname=self.host)
        with conn, conn.makefile("rb") as stream:
            conn.sendall(data)
            for line in stream:
                status, result = json.loads(line)
                if status == "end":
                    return
                if status == "error":
                    raise ValueError(result)
                yield result
        raise OSError("Сервер прервал передачу")
