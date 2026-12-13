"""Общие настройки запуска. main.py вызывает load_app_settings() один раз. Эти значения нужны
для связи с VK и хранения базы; ключ каталога фильмов читает другой файл:
modules/movies/config.py.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

# __file__ — путь к этому файлу. resolve() получает абсолютный путь, parent — папку
# проекта.
PROJECT_DIR = Path(__file__).resolve().parent


@dataclass(frozen=True)
class AppSettings:
    """Данные для одного запуска. Декоратор @dataclass создаёт конструктор по полям;
    frozen=True защищает поля от обычного присваивания после создания.
    """
    # repr=False скрывает значение в обычном текстовом представлении объекта, но не шифрует
    # ключ. vk_group_id — ID сообщества, allowed_user_id — ID человека.
    vk_token: str = field(repr=False)
    vk_group_id: int
    allowed_user_id: int | None
    db_path: str
    # Это флаг подробности сообщений, а не кнопка запуска отладчика PyCharm.
    debug: bool
    # Пустой список — только ручные команды. Случайной рассылки всем из users нет.
    morning_users: tuple[int, ...] = ()
    morning_time: str = "08:00"


def _positive_id(name: str) -> int:
    """Берёт из окружения строку с указанным именем, проверяет и возвращает целое число. При
    опечатке поднимает ValueError с именем настройки, чтобы было понятно, где исправить.
    """
    # os.getenv возвращает строку; strip() убирает пробелы по краям. Благодаря or проверка
    # int(value) не выполняется, если строка содержит буквы.
    value = os.getenv(name, "").strip()
    if not value.isascii() or not value.isdigit() or int(value) <= 0:
        raise ValueError(f"{name}: нужен положительный числовой ID без ссылки.")
    return int(value)


def get_db_path() -> str:
    """Путь к общей SQLite. Его одинаково читают бот и просмотрщик журнала, даже без ключей."""
    load_dotenv(PROJECT_DIR / ".env")
    db_path = os.getenv("DB_PATH", "").strip() or "bot_database.sqlite"
    # Относительный путь отсчитываем от main.py, а не от места запуска терминала.
    return str(PROJECT_DIR / db_path) if db_path != ":memory:" else db_path


def load_app_settings() -> AppSettings:
    """Читает .env, применяет значения по умолчанию и возвращает один AppSettings. Даже при
    запуске из другой папки ищет файл рядом с этим модулем.
    """
    # load_dotenv добавляет пары ИМЯ=значение в окружение процесса. По умолчанию уже
    # заданные переменные окружения сохраняют приоритет.
    db_path = get_db_path()  # заодно читает .env, поэтому ниже доступны все настройки
    token = os.getenv("VK_BOT_TOKEN", "").strip()
    if not token:
        raise ValueError("Не задан VK_BOT_TOKEN — ключ доступа сообщества.")
    users = []
    for item in os.getenv("MORNING_USERS", "").split(","):
        item = item.strip()
        if not item:
            continue
        if not item.isascii() or not item.isdigit() or not 0 < int(item) < 2**63:
            raise ValueError("MORNING_USERS: нужны числовые ID через запятую")
        users.append(int(item))
    if users and db_path == ":memory:":
        raise ValueError("Для расписания укажи постоянный файл DB_PATH")
    from datetime import datetime
    clock = os.getenv("MORNING_TIME", "08:00").strip()
    if len(clock) != 5 or datetime.strptime(clock, "%H:%M").strftime("%H:%M") != clock:
        raise ValueError("MORNING_TIME: укажи ЧЧ:ММ")
    if not "00:15" <= clock <= "22:00":
        raise ValueError("MORNING_TIME: выбери время с 00:15 до 22:00, чтобы окно было в одних сутках")
    return AppSettings(
        morning_users=tuple(dict.fromkeys(users)),
        morning_time=clock,
        vk_token=token,
        vk_group_id=_positive_id("VK_GROUP_ID"),
        # Вернётся None, если ограничения нет. Тогда обработчик может отвечать разным
        # людям, каждому в его личный диалог.
        allowed_user_id=_positive_id("VK_ALLOWED_USER_ID") if os.getenv("VK_ALLOWED_USER_ID", "").strip() else None,
        # ':memory:' — специальное имя SQLite, а не путь. Тестовые данные такой базы живут
        # только до закрытия соединения.
        db_path=db_path,
        debug=os.getenv("DEBUG", "").lower() in ("true", "1", "yes"),
    )
