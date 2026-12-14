"""Командная строка локального хранилища."""

import argparse
import json
import sys

from storage import Storage


def build_parser():
    parser = argparse.ArgumentParser(description="Локальное хранилище ключей и значений")
    commands = parser.add_subparsers(dest="command", required=True, title="Команды")

    def add_command(name, description):
        command = commands.add_parser(name, help=description, description=description)
        command.add_argument("path", metavar="ХРАНИЛИЩЕ", help="путь к файлу")
        return command

    add_command("create", "создать хранилище")

    put = add_command("set", "добавить или заменить пары")
    put.add_argument("pairs", nargs="+", metavar="ПАРА", help="ключ значение [ключ значение ...]")
    put.add_argument("--text", action="store_true", help="сохранить все значения как строки")

    get = add_command("get", "получить значение")
    get.add_argument("key", metavar="КЛЮЧ")
    delete = add_command("delete", "удалить ключ")
    delete.add_argument("key", metavar="КЛЮЧ")

    add_command("list", "вывести все пары в формате JSON Lines")
    load = add_command("load", "загрузить пары из файла JSON Lines")
    load.add_argument("source", metavar="ФАЙЛ", help='по одной паре ["ключ", значение] в строке')
    return parser


def parse_value(text):
    """Если значение не распознаётся как JSON, оставить его строкой."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def load_file(db, source):
    with open(source, encoding="utf-8-sig") as file:
        for number, line in enumerate(file, 1):
            try:
                pair = json.loads(line)
            except ValueError:
                raise ValueError(f"Строка {number}. Некорректный JSON") from None
            if not isinstance(pair, list) or len(pair) != 2 or not isinstance(pair[0], str):
                raise ValueError(f'Строка {number}. Ожидается пара ["ключ", значение]')
            key, value = pair
            db.set(key, value)


def run(args):
    if args.command == "create":
        Storage.create(args.path)
        return

    with Storage(args.path) as db:
        if args.command == "set":
            if len(args.pairs) % 2:
                raise ValueError("Для каждого ключа укажите значение")
            for i in range(0, len(args.pairs), 2):
                key, value = args.pairs[i:i + 2]
                if not args.text:
                    value = parse_value(value)
                db.set(key, value)
        elif args.command == "get":
            value = db.get(args.key)
            if not isinstance(value, str):
                value = json.dumps(value, ensure_ascii=False)
            print(value)
        elif args.command == "delete":
            db.delete(args.key)
        elif args.command == "list":
            for pair in db.items():
                print(json.dumps(pair, ensure_ascii=False))
        elif args.command == "load":
            load_file(db, args.source)


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        run(args)
        return 0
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
    # При перенаправлении вывода в файл Windows может выбрать другую кодировку.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(main())
