"""Проверки V1.6: запуск без VK, восстановление, миграция и защита истории."""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

from core.database import Database
from core.executor import execute
from core.router import CommandRouter, Reply
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository


class ExecutorTests(unittest.TestCase):
    """Проверяет внутренний запуск, перенос старой базы и сохранность карточек."""
    def test_internal_restart_and_permissions(self):
        """Повтор того же задания после перезапуска не вызывает отправку."""
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "bot.sqlite")
            router = CommandRouter()
            send = Mock(return_value=15)
            history = Mock()
            router.register(("тест",), lambda uid: Reply("Ответ", history), action="demo.test")
            args = dict(action="demo.test", run_key="morning:2026-12-13", allowed_user_id=101)
            with closing(Database(path)) as db:
                self.assertFalse(execute(router, db, send, user_id=102, **args))
                send.assert_not_called()
                self.assertTrue(execute(router, db, send, user_id=101, **args))
            with closing(Database(path)) as db:
                self.assertFalse(execute(router, db, send, user_id=101, **args))
                rows = db.connection.execute("SELECT * FROM event_log ORDER BY id").fetchall()
                self.assertEqual(len(rows), 2)
                self.assertIsNone(rows[0]["message_id"])
                self.assertEqual(rows[1]["trigger_kind"], "internal")
                self.assertEqual(rows[0]["run_id"], rows[1]["run_id"])
                self.assertGreaterEqual(rows[1]["duration_ms"], 0)
            send.assert_called_once()
            history.assert_called_once()

    def test_old_log_and_history(self):
        """В схеме 2 ещё нет полей источника и длительности."""
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "old.sqlite")
            with closing(sqlite3.connect(path)) as old:
                old.executescript("""
                    PRAGMA user_version=2;
                    CREATE TABLE event_log(id INTEGER PRIMARY KEY, created_at TEXT, vk_id INTEGER,
                        event TEXT, category TEXT, message_id INTEGER, command TEXT, error_type TEXT);
                    INSERT INTO event_log VALUES(1,'2026-12-12',101,'старое','команда',9,'фильм',NULL);
                    CREATE TABLE answered_commands(vk_id INTEGER, message_id INTEGER, PRIMARY KEY(vk_id,message_id));
                    INSERT INTO answered_commands VALUES(101,9);
                """)
            for _ in range(2):
                with closing(Database(path)) as db:
                    self.assertTrue(db.already_answered(101, 9))
                    self.assertEqual(db.connection.execute("SELECT event FROM event_log").fetchone()[0], "старое")
                    self.assertEqual(db.connection.execute("PRAGMA user_version").fetchone()[0], 3)

    def test_preserve_movie(self):
        """Неполный ответ с новым рейтингом не стирает постер и закладку."""
        with closing(Database(":memory:")) as db:
            db.connection.execute("PRAGMA foreign_keys=ON")
            repo = MovieRepository(db.connection)
            db.ensure_user(101)
            repo.add_to_waiting_list(101, Movie(42, "Маяк", poster_url="cover", description="Текст"))
            repo.save_movie(Movie(42, "Маяк", rating=8.2))
            movie, = repo.get_waiting_list(101)
            self.assertEqual((movie.rating, movie.poster_url, movie.description), (8.2, "cover", "Текст"))
