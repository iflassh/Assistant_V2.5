"""Выбор модуля по команде. Здесь нет VK, SQLite, фильмов и новостей.

При запуске модули записывают сюда свои команды. Во время работы по одному
тексту выбирается ровно один обработчик. Для таймера регистрируется отдельная подготовка ответа.
"""
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Card:
    """Одна самостоятельная часть ответа. Ключ объекта определяет модуль."""
    key: int
    text: str
    poster: str = ""
    # Каждая тройка: надпись, имя зарегистрированного действия, номер объекта.
    buttons: tuple[tuple[str, str, int], ...] = ()


@dataclass(frozen=True)
class Reply:
    """Что отправить и, если нужно, что записать после подтверждения доставки.

    Хватит Reply("текст"), если модулю не нужна своя история. Фильмы также
    передают функцию без аргументов: она запомнит ID выбранных фильмов.
    """
    text: str
    after_send: Callable[[], None] | None = None
    # Для журнала: удалось ли обновить каталог или пригодился старый кэш?
    data_source: str | None = None
    source_error: str | None = None
    poster: str = ""
    # Каждая тройка: надпись, имя зарегистрированного действия, номер объекта.
    buttons: tuple[tuple[str, str, int], ...] = ()
    cards: tuple[Card, ...] = ()


class CommandRouter:
    """Маршрутизатор: словарь «текст команды → функция модуля»."""

    def __init__(self) -> None:
        """Начинаем с пустого словаря; список команд собирает bootstrap.py."""
        # Callable[[int], Reply] — функция получает ID автора и возвращает Reply.
        self.scheduled = {}
        # Дополнительным задачам модуля планировщик передаст часы и права отправки.
        self.daily_jobs = []
        self._buttons = {}
        self._prefixes = {}
        self._commands: dict[str, str] = {}
        self._actions: dict[str, Callable[[int], Reply]] = {}

    def register(self, words: tuple[str, ...], prepare: Callable[[int], Reply], *,
                 action: str | None = None) -> None:
        """Привязывает слова к функции один раз, при запуске. Совпадение — ошибка настройки."""
        keys = [word.strip().casefold() for word in words]
        if not keys or not all(keys):
            raise ValueError("Для команды нужно хотя бы одно непустое название")
        if len(set(keys)) != len(keys) or any(key in self._commands for key in keys):
            raise ValueError(f"Имя команды уже зарегистрировано или повторяется: {words}")
        # У старых учебных модулей первым словом можно пользоваться как именем.
        name = keys[0] if action is None else action.strip()
        if not name or name in self._actions:
            raise ValueError(f"Недопустимое или повторное действие: {name}")
        self._actions[name] = prepare
        for key in keys:
            self._commands[key] = name

    def register_button(self, action, prefix, handler):
        """Отдельный список разрешённых кнопок. Текстовая альтернатива: «слово ID»."""
        if action in self._buttons or prefix in self._prefixes:
            raise ValueError("Повторная регистрация кнопки")
        self._buttons[action] = handler
        self._prefixes[prefix] = action

    def parse_argument(self, text):
        """Берём последний номер, поэтому команда может состоять из нескольких слов."""
        prefix, _, value = text.strip().casefold().rpartition(" ")
        action = self._prefixes.get(prefix.strip())
        if action and value.isascii() and value.isdigit() and len(value) <= 19 and 0 < int(value) < 2**63:
            return action, int(value)
        return None

    def has_button(self, action):
        """Кнопка не может запустить произвольную функцию приложения."""
        return action in self._buttons

    def press(self, action, user_id, key):
        """Передаёт модулю проверенный номер и автора текущего события."""
        return self._buttons[action](user_id, key)

    def action_for(self, text: str) -> str | None:
        """Разные слова, например фильм и фильмы, ведут к одному действию."""
        return self._commands.get(text.strip().casefold())

    def resolve(self, action: str) -> Callable[[int], Reply]:
        """Внутренний вызов обходит разбор текста, но не реестр разрешённых действий."""
        return self._actions[action]

    def match(self, text: str) -> Callable[[int], Reply] | None:
        """Старый интерфейс оставлен для учебных примеров V1.5."""
        name = self.action_for(text)
        return self.resolve(name) if name else None
