"""Общая база: пользователи, подтверждённые команды и отдельный журнал событий.
Каталог фильмов и личные показы остаются в MovieRepository."""

import json
import logging
import sqlite3
from collections.abc import Callable
from contextlib import nullcontext
from typing import Optional

from core.events import EventType
from core.models import User

logger = logging.getLogger(__name__)


class Database:
    """Владелец соединения с базой. Идентификатор пользователя общий для всех модулей, поэтому
    операции с таблицей users находятся здесь.
    """

    def __init__(self, db_path: str):
        """Открывает или создаёт файл по db_path и готовит общие таблицы. Значение ':memory:'
        создаёт временную базу в оперативной памяти.
        """
        # check_same_thread=False снимает проверку обращения из другого потока. Это не
        # синхронизация одновременных записей. В текущем боте события разбираются по
        # очереди.
        self._conn = sqlite3.connect(db_path, check_same_thread=False)

        # Доступ к колонкам по имени: row["vk_id"] вместо row[0].
        self._conn.row_factory = sqlite3.Row

        self._init_shared_schema()

    # ------------------------------------------------------------------
    # Служебное
    # ------------------------------------------------------------------

    @property
    def connection(self) -> sqlite3.Connection:
        """Свойство @property читают как db.connection, без скобок. Так другие части получают
        уже открытое соединение; у демо и при реальном запуске один и тот же способ
        подключения.
        """
        return self._conn

    def _init_shared_schema(self) -> None:
        """Готовит общие таблицы. Новая версия добавляет журнал без очистки прежней базы."""
        # executescript передаёт SQL SQLite. PRIMARY KEY делает vk_id уникальным; IF NOT
        # EXISTS позволяет запускать программу с уже заполненной базой.
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                vk_id INTEGER PRIMARY KEY
            );
            CREATE TABLE IF NOT EXISTS answered_commands (
                vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                message_id INTEGER NOT NULL,
                PRIMARY KEY (vk_id, message_id)
            );
            -- id определяет порядок даже у записей в одну и ту же секунду.
            -- CURRENT_TIMESTAMP заполняет время в UTC. Пользователю не обязательно
            -- уже быть в users: первое событие возникает до выполнения команды.
            CREATE TABLE IF NOT EXISTS event_log (
                id INTEGER PRIMARY KEY,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                vk_id INTEGER,
                event TEXT NOT NULL,
                category TEXT NOT NULL,
                message_id INTEGER,
                command TEXT,
                error_type TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_event_log_category ON event_log(category, id);
            CREATE INDEX IF NOT EXISTS idx_event_log_user ON event_log(vk_id, id);
            """
        )
        # Один раз переносим подтверждённые команды из прежней учебной версии.
        # Старую таблицу оставляем: сам каталог и история фильмов не переписываются.
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 2:
            with self._conn:
                if version == 0:
                    old = self._conn.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='movie_answered_commands'"
                    ).fetchone()
                    if old is not None:
                        self._conn.execute(
                            "INSERT OR IGNORE INTO answered_commands (vk_id, message_id) "
                            "SELECT vk_id, message_id FROM movie_answered_commands"
                        )
                # В версии 1 перенос уже сделан; выше добавились только таблица журнала и индексы.
                self._conn.execute("PRAGMA user_version = 2")

        # Версия схемы не совпадает с версией приложения. Старые строки
        # остаются, новые столбцы для них будут NULL («раньше не собирали»).
        if version < 3:
            with self._conn:
                self._conn.execute("BEGIN")
                columns = {row[1] for row in self._conn.execute("PRAGMA table_info(event_log)")}
                for name in ("run_id", "trigger_kind", "action", "data_source", "source_error", "duration_ms"):
                    if name not in columns:
                        kind = "INTEGER" if name == "duration_ms" else "TEXT"
                        self._conn.execute(f"ALTER TABLE event_log ADD COLUMN {name} {kind}")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_event_run ON event_log(run_id)")
                self._conn.execute("""
                    CREATE TABLE IF NOT EXISTS completed_runs (
                        vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                        action TEXT NOT NULL, run_key TEXT NOT NULL,
                        confirmed_at TEXT DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY(vk_id, action, run_key)
                    )""")
                self._conn.execute("PRAGMA user_version = 3")

        # Состав подборки фиксируем до сети. Одно сообщение может быть принято,
        # даже если следующий запрос к VK завершится ошибкой.
        self._conn.executescript("""
            CREATE TABLE IF NOT EXISTS deliveries(
                request_id TEXT NOT NULL, vk_id INTEGER NOT NULL, action TEXT NOT NULL,
                item_key INTEGER NOT NULL, body TEXT NOT NULL, poster TEXT NOT NULL,
                confirmation INTEGER, PRIMARY KEY(request_id, item_key));
            CREATE UNIQUE INDEX IF NOT EXISTS idx_delivery_once
                ON deliveries(vk_id, action, item_key) WHERE confirmation IS NOT NULL;
        """)

        # Старые запланированные карточки V1.8 были без кнопок.
        if "buttons" not in {r[1] for r in self._conn.execute("PRAGMA table_info(deliveries)")}:
            with self._conn:
                self._conn.execute("ALTER TABLE deliveries ADD COLUMN buttons TEXT DEFAULT '[]'")

    @staticmethod
    def restore_buttons(row):
        """При повторе берём кнопки исходной карточки, а не последнего фильма."""
        return tuple(tuple(button) for button in json.loads(row["buttons"]))

    def delivered_keys(self, user_id, action):
        """Для двух разных сценариев один и тот же объект имеет разную историю."""
        return {r[0] for r in self._conn.execute(
            "SELECT item_key FROM deliveries WHERE vk_id=? AND action=? AND confirmation IS NOT NULL",
            (user_id, action))}

    def plan_cards(self, request_id, user_id, action, cards):
        """Сохраняем именно выбранные части, чтобы повтор не заменил их новыми."""
        with self._conn:
            self._conn.executemany("""INSERT INTO deliveries
                (request_id,vk_id,action,item_key,body,poster,buttons) VALUES (?,?,?,?,?,?,?)""",
                [(request_id, user_id, action, c.key, c.text, c.poster, json.dumps(c.buttons)) for c in cards])

    def planned(self, request_id):
        """Читает состав прежней отправки по порядку, включая уже подтверждённые части."""
        return self._conn.execute(
            "SELECT * FROM deliveries WHERE request_id=? ORDER BY rowid", (request_id,)).fetchall()

    def confirm_card(self, request_id, key, confirmation):
        """После подтверждения достаточно ID. Большой текст и ссылку больше не храним."""
        with self._conn:
            self._conn.execute("""UPDATE deliveries SET confirmation=?, body='', poster='', buttons='[]'
                WHERE request_id=? AND item_key=?""", (confirmation, request_id, key))

    def completed(self, user_id: int, action: str, key: str) -> bool:
        """Для внутренних запусков нет номера сообщения VK. Их различает ключ задачи."""
        return self._conn.execute(
            "SELECT 1 FROM completed_runs WHERE vk_id=? AND action=? AND run_key=?",
            (user_id, action, key),
        ).fetchone() is not None

    def confirm_run(self, user_id: int, action: str, key: str,
                    after_send: Callable[[], None] | None) -> None:
        """Фиксируем внутренний запуск и его последствия вместе, как confirm_reply."""
        with self._conn:
            self._conn.execute("INSERT OR IGNORE INTO users(vk_id) VALUES (?)", (user_id,))
            inserted = self._conn.execute(
                "INSERT OR IGNORE INTO completed_runs(vk_id, action, run_key) VALUES (?, ?, ?)",
                (user_id, action, key),
            )
            if inserted.rowcount and after_send:
                after_send()

    def log_event(self, event: EventType, *, vk_id: int | None = None,
                  message_id: int | None = None, command: str | None = None,
                  error: Exception | None = None, run_id: str | None = None,
                  trigger_kind: str | None = None, action: str | None = None,
                  data_source: str | None = None, source_error: str | None = None,
                  duration_ms: int | None = None) -> None:
        """Отражает событие в консоли и в event_log. Сбой записи журнала не отменяет ответ.

        Передавай только известное имя команды. Текст переписки и содержимое исключения
        не сохраняем: для диагностики достаточно этапа и типа ошибки (например, ReadTimeout).
        """
        error_type = type(error).__name__ if error is not None else None
        logger.log(event.level, "[%s] %s | vk_id=%s msg=%s команда=%s%s | запуск=%s %s %s | данные=%s сбой=%s мс=%s",
                   event.category, event.name, vk_id, message_id, command,
                   f" | ошибка={error_type}" if error_type else "", run_id, trigger_kind, action, data_source, source_error, duration_ms)
        try:
            # Обычно запись сразу фиксируется и видна из другого терминала. Если модуль
            # уже начал транзакцию, не делаем чужой commit: её завершит сам владелец.
            scope = nullcontext() if self._conn.in_transaction else self._conn
            with scope:
                self._conn.execute(
                    "INSERT INTO event_log (vk_id, event, category, message_id, command, error_type, "
                    "run_id, trigger_kind, action, data_source, source_error, duration_ms) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (vk_id, event.name, event.category, message_id, command, error_type,
                     run_id, trigger_kind, action, data_source, source_error, duration_ms),
                )
        except sqlite3.Error as exc:
            # Запасной вывод только в консоль, без повторного вызова log_event().
            logger.warning("Не удалось записать событие в event_log (%s).",
                           getattr(exc, "sqlite_errorname", type(exc).__name__))

    def already_answered(self, vk_id: int, message_id: int) -> bool:
        """Одно и то же событие не должно повторно запускать ни фильмы, ни другой модуль."""
        row = self._conn.execute(
            "SELECT 1 FROM answered_commands WHERE vk_id = ? AND message_id = ?",
            (vk_id, message_id),
        ).fetchone()
        return row is not None

    def confirm_reply(self, vk_id: int, message_id: int, after_send: Callable[[], None] | None) -> None:
        """После подтверждения VK сохраняет команду и историю модуля одной транзакцией.

        Функция модуля, если передана, пишет в то же соединение. Она не должна
        делать собственный commit, закрывать соединение или ходить в сеть.
        """
        with self._conn:
            # В этой версии бот обслуживает события по очереди. Даже повторный вызов
            # подтверждения не должен выполнить after_send дважды.
            if self.already_answered(vk_id, message_id):
                return
            self._conn.execute("INSERT OR IGNORE INTO users (vk_id) VALUES (?)", (vk_id,))
            self._conn.execute(
                "INSERT INTO answered_commands (vk_id, message_id) VALUES (?, ?)", (vk_id, message_id)
            )
            if after_send is not None:
                after_send()

    def close(self) -> None:
        """Освобождает соединение. Данные в файле сохраняются после завершённых транзакций, а
        база ':memory:' исчезнет при закрытии последнего подключения к ней.
        """
        self._conn.close()

    # ------------------------------------------------------------------
    # Общие данные: пользователи
    # ------------------------------------------------------------------

    def ensure_user(self, vk_id: int) -> None:
        """Создаёт строку с этим vk_id, если её ещё нет. Можно вызывать при каждой команде.
        Ничего не возвращает: важен результат записи в базе.
        """
        # with self._conn применяет изменения при успешном выходе или откатывает транзакцию
        # при ошибке. Конструкция не закрывает соединение.
        with self._conn:
            # Знак ? — место для значения, переданного отдельно от SQL. (vk_id,) — кортеж
            # из одного элемента; запятая здесь обязательна.
            self._conn.execute(
                "INSERT OR IGNORE INTO users (vk_id) VALUES (?)", (vk_id,)
            )

    def user_exists(self, vk_id: int) -> bool:
        """Ищет одну строку с указанным VK ID и возвращает True либо False. Поиск не создаёт
        пользователя.
        """
        # SELECT 1 нужен только для проверки наличия строки. fetchone() возвращает одну
        # строку или None.
        row = self._conn.execute(
            "SELECT 1 FROM users WHERE vk_id = ?", (vk_id,)
        ).fetchone()
        return row is not None

    def get_user(self, vk_id: int) -> Optional[User]:
        """Возвращает User с указанным vk_id или None, если такой строки нет. Жанры не
        подгружаются: Engine создаёт отдельный MoviePreferences с данными из репозитория
        модуля.
        """
        if not self.user_exists(vk_id):
            return None
        return User(vk_id=vk_id)


# --- Самопроверка ядра ---
if __name__ == "__main__":
    import os

    # Самопроверка при прямом запуске пересоздаёт test_core_db.sqlite в текущей папке. Имя
    # фиксировано: это должен быть только одноразовый тестовый файл.
    TEST_DB = "test_core_db.sqlite"
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)

    db = Database(TEST_DB)
    db.ensure_user(1)
    print("Пользователь существует:", db.user_exists(1))
    print("Пользователь:", db.get_user(1))
    print("Несуществующий:", db.get_user(999))

    db.close()
    os.remove(TEST_DB)
    print("✓ Проверки ядра Database прошли")
