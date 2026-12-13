"""Проверки расширения: общие команды, отсутствие повторов и обновление старой базы.

Фразы про новости ниже — тестовые данные. В живом боте включены только фильмы.
"""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from core.database import Database
from core.router import CommandRouter, Reply
from modules.movies.commands import register as register_movies
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from modules.movies.services.engine import MovieRecommendationEngine
from vk.handler import handle_event


class RoutingTests(unittest.TestCase):
    """Проверяем совместную работу модулей, а не только поиск ключа словаря."""

    def test_only_selected_module_runs_and_replayed_event_is_ignored(self):
        """Новости проходят тот же путь VK и не вызывают подбор фильмов или другой модуль."""
        with closing(Database(":memory:")) as db:
            router = CommandRouter()
            register_movies(router, db, settings=MovieSettings())
            city = Mock(return_value=Reply("Учебная городская новость"))
            tech = Mock(return_value=Reply("Учебная заметка про технологии"))
            router.register(("город", "афиша"), city)
            router.register(("технологии",), tech)
            send = Mock(return_value=12)
            message = {"peer_id": 101, "from_id": 101, "conversation_message_id": 7, "text": " АФИША "}
            event = {"type": "message_new", "object": {"message": message}}
            with patch.object(MovieRecommendationEngine, "recommend_for_user") as films:
                handle_event(event, router, db, send)
                handle_event(event, router, db, send)
                city.assert_called_once_with(101)
                tech.assert_not_called()
                films.assert_not_called()
                send.assert_called_once()
                self.assertEqual(send.call_args.args[:2], (101, "Учебная городская новость"))
                self.assertTrue(db.already_answered(101, 7))
                # Новое сообщение того же автора может выбрать уже другой модуль.
                message.update(text="технологии", conversation_message_id=8)
                handle_event(event, router, db, send)
                self.assertEqual(send.call_args.args[:2], (101, "Учебная заметка про технологии"))
                tech.assert_called_once_with(101)
                films.assert_not_called()
                self.assertEqual(send.call_count, 2)

    def test_registration_collision_never_steals_or_partly_adds_commands(self):
        """Опечатка при старте не перезаписывает рабочую команду другого модуля."""
        router = CommandRouter()
        old, other = Mock(), Mock()
        router.register(("город",), old)
        for bad in (("события", " ГОРОД "), ("вчера", "ВЧЕРА"), ("",), ()):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                router.register(bad, other)
        self.assertIs(router.match("город"), old)
        self.assertIsNone(router.match("события"))
        self.assertIsNone(router.match("вчера"))

    def test_receipt_and_module_history_are_one_transaction(self):
        """Сбой записи в историю не оставляет ни полупустую историю, ни ложное «ответили»."""
        with closing(Database(":memory:")) as db:
            repo = MovieRepository(db.connection)
            db.ensure_user(55)
            repo.save_movie(Movie(7, "Учебный фильм"))

            def failing_write():
                """Имитируем сбой уже после первой записи в том же соединении."""
                repo.write_shown_ids(55, [7])
                raise RuntimeError("ошибка записи")

            with self.assertRaises(RuntimeError):
                db.confirm_reply(55, 9, failing_write)
            self.assertFalse(db.already_answered(55, 9))
            self.assertEqual(repo.get_shown_ids(55), set())
            db.confirm_reply(55, 9, lambda: repo.write_shown_ids(55, [7]))
            extra = Mock()
            db.confirm_reply(55, 9, extra)
            extra.assert_not_called()
            self.assertTrue(db.already_answered(55, 9))
            self.assertEqual(repo.get_shown_ids(55), {7})

    def test_open_old_database_keeps_previous_commands_and_shown_films(self):
        """Открываем файл со схемой прежней версии дважды; старый ответ не повторится."""
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "old.sqlite")
            with closing(sqlite3.connect(path)) as old:
                old.executescript("""
                    CREATE TABLE users (vk_id INTEGER PRIMARY KEY);
                    CREATE TABLE movie_answered_commands (
                        vk_id INTEGER NOT NULL REFERENCES users(vk_id), message_id INTEGER NOT NULL,
                        PRIMARY KEY (vk_id, message_id));
                    CREATE TABLE user_shown_movies (
                        vk_id INTEGER NOT NULL, kinopoisk_id INTEGER NOT NULL,
                        shown_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (vk_id, kinopoisk_id));
                    INSERT INTO users VALUES (55);
                    INSERT INTO movie_answered_commands VALUES (55, 3);
                    INSERT INTO user_shown_movies (vk_id, kinopoisk_id) VALUES (55, 7);
                """)
            for attempt in (1, 2):
                with closing(Database(path)) as db:
                    repo = MovieRepository(db.connection)
                    self.assertTrue(db.already_answered(55, 3))
                    self.assertEqual(repo.get_shown_ids(55), {7})
                    if attempt == 1:
                        db.confirm_reply(55, 4, None)
                    else:
                        self.assertTrue(db.already_answered(55, 4))


if __name__ == "__main__":
    unittest.main()
