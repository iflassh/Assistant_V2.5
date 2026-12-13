"""Проверки журнала на временной SQLite: что увидит оператор и что изменится у пользователя."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from core.database import Database
from core.events import COMMAND_RECEIVED
from core.router import CommandRouter, Reply
from vk.handler import DeliveryError, handle_event


class EventLogTests(unittest.TestCase):
    """VK заменён функцией send. Хранилище, маршрутизатор и обработчик настоящие."""

    def setUp(self):
        """Для каждого теста создаём отдельный файл; его можно открыть и вторым читателем."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "bot.sqlite")
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.prepare = Mock(return_value=Reply("Тестовый ответ"))
        self.router = CommandRouter()
        self.router.register(("фильм",), self.prepare)
        self.send = Mock(return_value=17)

    def handle(self, text="фильм", number=4, user=101, **fields):
        """Вводим одно сообщение в том же формате, что и при работе шлюза."""
        message = {"peer_id": user, "from_id": user, "text": text,
                   "conversation_message_id": number, **fields}
        handle_event({"type": "message_new", "object": {"message": message}},
                     self.router, self.db, self.send, allowed_user_id=101)

    def events(self):
        """Отдельное подключение увидит только уже зафиксированные записи, как show_logs.py."""
        with closing(sqlite3.connect(self.path)) as conn:
            return conn.execute(
                "SELECT category, event, vk_id, message_id, command, error_type FROM event_log ORDER BY id"
            ).fetchall()

    def test_request_visible_before_send_and_replay_does_not_duplicate_log(self):
        """Первый этап виден до отправки, второй только после подтверждения; дубль не отправляется."""
        received = ("команда", "Команда принята", 101, 4, "фильм", None)
        confirmed = ("отправка", "VK подтвердил отправку", 101, 4, "фильм", None)

        def while_sending(*_):
            """Во время вызова VK никто ещё не может видеть в журнале «отправлено»."""
            self.assertEqual(self.events(), [received])
            return 17

        self.send.side_effect = while_sending
        self.handle("  ФИЛЬМ ")
        self.handle()
        self.assertEqual(self.events(), [received, confirmed])
        self.send.assert_called_once()

    def test_retry_after_timeout_or_missing_confirmation_has_truthful_events(self):
        """Тайм-аут, некорректное подтверждение и успех различимы. Текст исключения не записан."""
        self.send.side_effect = [TimeoutError("секрет из запроса"), 0, 17]
        for error in (TimeoutError, DeliveryError):
            with self.assertRaises(error):
                self.handle()
            self.assertFalse(self.db.already_answered(101, 4))
        self.handle()
        self.assertEqual([(r[1], r[5]) for r in self.events() if r[0] == "отправка"], [
            ("Нет подтверждения от VK", "TimeoutError"),
            ("Нет подтверждения от VK", "DeliveryError"),
            ("VK подтвердил отправку", None),
        ])
        self.assertTrue(self.db.already_answered(101, 4))

    def test_preparation_failure_differs_from_history_failure_after_send(self):
        """До и после приёма ответа VK разные последствия, даже если итог обоих вызовов — ошибка."""
        self.prepare.side_effect = ValueError()
        with self.assertRaises(ValueError):
            self.handle()
        self.send.assert_not_called()
        self.prepare.side_effect = None
        self.prepare.return_value = Reply("Тест", after_send=Mock(side_effect=RuntimeError()))
        with self.assertRaises(RuntimeError):
            self.handle(number=5)
        self.assertEqual([(r[3], r[1]) for r in self.events()], [
            (4, "Команда принята"), (4, "Сбой подготовки ответа"),
            (5, "Команда принята"), (5, "VK подтвердил отправку"),
            (5, "Сбой записи истории после отправки"),
        ])
        self.send.assert_called_once()
        self.assertFalse(self.db.already_answered(101, 5))

    def test_ignored_messages_leave_no_private_text_or_user_in_log(self):
        """События вне разрешённого личного диалога и произвольный текст не идут в журнал."""
        self.handle("личное сообщение")
        self.handle(user=202)
        self.handle(out=1)
        self.handle(peer_id=2000000001)
        self.handle(number=0)
        self.assertEqual(self.events(), [])
        self.send.assert_not_called()

    def test_broken_log_does_not_prevent_a_reply_or_its_receipt(self):
        """Имитируем отказ одной таблицы, а не всего рабочего хранилища."""
        self.db.connection.execute("DROP TABLE event_log")
        with self.assertLogs("core.database", level="WARNING") as messages:
            self.handle()
        self.assertTrue(any("Не удалось записать событие" in line for line in messages.output))
        self.assertTrue(self.db.already_answered(101, 4))
        self.send.assert_called_once()

    def test_event_in_existing_transaction_does_not_commit_unrelated_work(self):
        """Журнал не должен зафиксировать изменения модуля, если модуль потом их откатит."""
        conn = self.db.connection
        with self.assertRaises(ValueError), conn:
            conn.execute("INSERT INTO users VALUES (991)")
            self.db.log_event(COMMAND_RECEIVED, vk_id=991)
            raise ValueError("отмена данных модуля")
        self.assertFalse(self.db.user_exists(991))
        self.assertEqual(self.events(), [])

    def test_upgrade_v1_preserves_records_and_logs_survive_restart(self):
        """Открываем файл прежней версии с подтверждённой командой, затем переоткрываем новую."""
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "previous.sqlite")
            with closing(sqlite3.connect(path)) as old:
                old.executescript("""
                    CREATE TABLE users (vk_id INTEGER PRIMARY KEY);
                    CREATE TABLE answered_commands (vk_id INTEGER, message_id INTEGER,
                        PRIMARY KEY(vk_id, message_id));
                    INSERT INTO users VALUES (101); INSERT INTO answered_commands VALUES (101, 3);
                    PRAGMA user_version=1;
                """)
            with closing(Database(path)) as upgraded:
                self.assertTrue(upgraded.already_answered(101, 3))
                self.assertEqual(upgraded.connection.execute("SELECT COUNT(*) FROM event_log").fetchone()[0], 0)
                upgraded.log_event(COMMAND_RECEIVED, vk_id=101, message_id=4, command="фильм")
            with closing(Database(path)) as reopened:
                row = reopened.connection.execute("SELECT created_at, event FROM event_log").fetchone()
                self.assertTrue(row["created_at"])
                self.assertEqual(row["event"], "Команда принята")
                self.assertTrue(reopened.already_answered(101, 3))


if __name__ == "__main__":
    unittest.main()
