"""Командная строка локального хранилища."""

import argparse
import json
import sys
from functools import partial

from storage import Storage
from storage.memory import limit_memory
from storage.operations import query


def build_parser():
    parser = argparse.ArgumentParser(description="Локальное хранилище")
    parser.add_argument("--memory", type=int, metavar="МиБ",
                        help="ограничить память процесса")
    parser.set_defaults(key="", ignore_case=False, role=None)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name, description, search=False):
        cmd = commands.add_parser(name, help=description,
                                  description=description)
        cmd.add_argument("path", metavar="ХРАНИЛИЩЕ",
                         help="путь к файлу или адрес сервера")
        if search:
            cmd.add_argument("-i", "--ignore-case", action="store_true",
                             help="искать без учёта регистра")
        return cmd

    add("create", "создать хранилище")
    put = add("set", "добавить или заменить пары")
    put.add_argument("pairs", nargs="+", metavar="ПАРА",
                     help="ключ значение [ключ значение ...]")
    find = add("find", "найти пары по значению", search=True)
    find.add_argument("value", metavar="ЗНАЧЕНИЕ")
    for cmd in (put, find):
        cmd.add_argument("--text", action="store_true",
                         help="считать значения строками")
    get = add("get", "получить значение", search=True)
    get.add_argument("key", metavar="КЛЮЧ")
    prefix = add("prefix", "найти пары по началу ключа", search=True)
    prefix.add_argument("key", metavar="ПРЕФИКС")
    add("keys", "вывести ключи")
    add("list", "вывести все пары в формате JSON Lines")
    add("delete", "удалить ключ").add_argument("key", metavar="КЛЮЧ")
    load = add("load", "загрузить пары из файла JSON Lines")
    load.add_argument("source", metavar="ФАЙЛ",
                      help='по одной паре ["ключ", значение] в строке')

    grant = add("grant", "выдать сетевой токен или сменить права")
    grant.add_argument("user", metavar="ИМЯ")
    grant.add_argument("role", choices=["read", "write"])
    add("revoke", "отозвать токен").add_argument("user", metavar="ИМЯ")
    server = add("serve", "открыть хранилище для сетевых запросов")
    server.add_argument("--host", default="127.0.0.1", help="адрес сервера")
    server.add_argument("--port", type=int, default=8765, help="порт TCP")
    server.add_argument("--cert", help="сертификат TLS в формате PEM")
    server.add_argument("--keyfile", help="файл закрытого ключа TLS")
    return parser


def parse_value(text):
    """Если значение не распознаётся как JSON, оставить его строкой."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def load_file(source):
    with open(source, encoding="utf-8-sig") as file:
        for number, line in enumerate(file, 1):
            try:
                pair = json.loads(line)
            except ValueError:
                raise ValueError(f"Строка {number}. Ошибка JSON") from None
            if (not isinstance(pair, list) or len(pair) != 2 or
                    not isinstance(pair[0], str)):
                raise ValueError(
                    f'Строка {number}. Ожидается пара ["ключ", значение]'
                )
            yield pair


def requests(args):
    """Каждая пара в set и load образует отдельный запрос."""
    action = args.command
    if action == "set":
        if len(args.pairs) % 2:
            raise ValueError("Для каждого ключа укажите значение")
        for i in range(0, len(args.pairs), 2):
            key, value = args.pairs[i:i + 2]
            if not args.text:
                value = parse_value(value)
            yield action, key, value, False
        return
    if action == "load":
        for key, value in load_file(args.source):
            yield "set", key, value, False
        return
    value = None
    if action == "find":
        value = args.value if args.text else parse_value(args.value)
    yield action, args.key, value, args.ignore_case


def execute(args, request):
    for params in requests(args):
        for result in request(*params):
            if args.command == "get" and isinstance(result, str):
                print(result)
            else:
                print(json.dumps(result, ensure_ascii=False))


def run(args):
    if args.memory is not None:
        limit_memory(args.memory)
    if args.command == "create":
        Storage.create(args.path)
    elif args.command in ("grant", "revoke"):
        from storage.network import change_access
        token = change_access(args.path, args.user, args.role)
        if token:
            print(token)
    elif args.command == "serve":
        from storage.network import serve
        serve(args.path, args.host, args.port, args.cert, args.keyfile)
    elif args.path.startswith(("tcp://", "tls://")):
        from storage.network import Client
        execute(args, Client(args.path).query)
    else:
        with Storage(args.path) as db:
            execute(args, partial(query, db))


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        run(args)
        return 0
    except KeyboardInterrupt:
        return 130
    except MemoryError:
        message = "Недостаточно памяти. Увеличьте --memory"
    except EOFError:
        message = "Не указан токен"
    except FileExistsError:
        message = "Файл уже существует"
    except FileNotFoundError as error:
        message = f"Файл не найден — {error.filename}"
    except KeyError as error:
        message = f"Ключ не найден — {error.args[0]}"
    except (OSError, ValueError, OverflowError, RecursionError) as error:
        message = str(error)
    print(f"Ошибка. {message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
