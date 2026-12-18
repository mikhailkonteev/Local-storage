"""Операции, доступные из командной строки и по сети."""


def query(db, action, key="", value=None, ignore_case=False):
    """Выдаёт результаты по одному, в том числе для больших выборок."""
    if not isinstance(key, str) or not isinstance(ignore_case, bool):
        raise ValueError("Неверные параметры запроса")
    if action == "get":
        yield db.get(key, ignore_case)
    elif action == "list":
        yield from db.items()
    elif action == "keys":
        yield from db.keys()
    elif action == "prefix":
        yield from db.prefix(key, ignore_case)
    elif action == "find":
        yield from db.find(value, ignore_case)
    elif action == "set":
        db.set(key, value)
    elif action == "delete":
        db.delete(key)
    else:
        raise ValueError("Неизвестная команда")
