"""Сквозные проверки V2.4–2.5 без токенов, реальных сообщений и рабочей базы."""
import json
import sqlite3
import tempfile
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

from bootstrap import build_scheduler
from clear_all_data import reset, TABLES
from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from modules.movies.services.personal import PersonalStrategy, profile
from test_vk_movies import event
from vk.handler import handle_event
from vk.keyboards import keyboard


class PersonalTests(TestCase):
    """Два зрителя с общим каталогом, но разными решениями."""

    def setUp(self):
        """Первый фильм уже видели оба человека, остальные ещё в каталоге."""
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.repo = MovieRepository(self.db.connection)
        self.router = CommandRouter()
        register(self.router, self.db, settings=MovieSettings(api_key="demo"))
        self.send = Mock(return_value=123)
        self.repo.save_movies([Movie(i, f"Номер {i}", "movie", 8, 50000, [tag])
                               for i, tag in enumerate(["драма", "комедия", "драма", "драма"], 1)])
        for uid in (101, 202):
            self.db.ensure_user(uid)
            self.repo.mark_movies_shown(uid, [1])

    def message(self, number, text, **fields):
        """Событие проходит через настоящий обработчик и маршрутизатор."""
        handle_event(event(number=number, text=text, **fields), self.router, self.db, self.send)
        return self.send.call_args

    def test_edit(self):
        """Нажатие, исправление, повтор старого события и снятие отметки."""
        reply = self.message(1, "оценить 1")
        lines = json.loads(keyboard(reply.kwargs["buttons"]))["buttons"]
        buttons = {b["action"]["label"]: b["action"]["payload"] for line in lines for b in line}
        self.message(2, "10", payload=buttons["10"])
        self.assertEqual(self.repo.review(101, 1), 10)
        self.message(3, "оценка 2 1")
        self.message(2, "10", payload=buttons["10"])
        self.assertEqual(self.repo.review(101, 1), 2)
        self.assertIn("2/10", self.message(4, "мои оценки").args[1])
        self.assertEqual(len(json.loads(keyboard(self.message(5, "оценить 1").kwargs["buttons"]))["buttons"]), 6)
        self.message(6, "снять оценку 1")
        self.assertIsNone(self.repo.review(101, 1))

    def test_access(self):
        """Знакомый ID без права просмотра и неверная оценка отвергаются."""
        self.message(1, "не интересно 1", user=303)
        self.assertIsNone(self.repo.review(303, 1))
        with self.assertRaises(ValueError):
            self.repo.write_review(101, 1, 11)
        self.message(2, "не интересно 1")
        self.assertEqual(self.repo.review(101, 1), 0)
        self.assertIsNone(self.repo.review(202, 1))

    @patch("modules.movies.client.MovieApiClient.fetch_movies", return_value=[])
    def test_two_viewers(self, fetch):
        """При равном качестве разные оценки дают разный первый фильм."""
        self.message(1, "оценка 10 1")
        self.message(1, "оценка 1 1", user=202)
        first = self.message(2, "фильм")
        self.assertEqual([b[2] for b in first.kwargs["buttons"]], [3, 4, 2])
        self.assertEqual(self.message(2, "фильм", user=202).kwargs["buttons"][0][2], 2)

    def test_schedule(self):
        """Отказ в одной ленте влияет на оба способа запроса премьер только у автора."""
        from datetime import datetime
        from modules.movies.client import LOCAL
        now = datetime.now(LOCAL)
        movie = self.repo.get_movie(1)
        movie.premiere_ru = now.date().isoformat()
        self.repo.replace_releases([movie], int(now.timestamp()))
        self.message(1, "не интересно 1")
        prepare = self.router.scheduled["movies.new_releases"][1]
        self.assertFalse(prepare(101, now).cards)
        self.assertFalse(self.router.match("новинки")(101, now).cards)
        self.assertEqual(prepare(202, now).cards[0].key, 1)

    def test_priority(self):
        """Оценка сильнее закладки и интереса. Удаление возвращает прежний сигнал."""
        self.message(1, "в кино 1")
        self.repo.add_to_waiting_list(101, self.repo.get_movie(1))
        for value, expected in [(1, -0.4), (10, 0.4), (None, 0.8*0.4/1.4)]:
            self.repo.write_review(101, 1, value)
            prefs, excluded = profile([], self.repo.signals(101))
            self.assertAlmostEqual(prefs.genre_weights["драма"], expected)
            self.assertEqual(excluded, {1} if value is not None else set())
            self.assertEqual(self.repo.feedback_state(101, 1), (True, True))

    def test_diversity(self):
        """При равенстве оценок выбираем другой жанр, а не три одинаковых фильма."""
        prefs, _ = profile([], [])
        result = PersonalStrategy().pick(self.repo.get_catalog(), prefs)
        self.assertEqual([m.kinopoisk_id for m in result], [1, 2, 3])


class ResetTests(TestCase):
    """Проверяем только временный файл, не читаем .env."""

    def setUp(self):
        """Создаём базу, включая расписание и личные данные."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "база тест.sqlite"
        with closing(Database(str(self.path))) as db:
            router = CommandRouter()
            register(router, db, settings=MovieSettings(api_key="demo"))
            scheduler = build_scheduler(AppSettings("", 1, None, str(self.path), False), router, db, Mock())
            db.ensure_user(101)
            scheduler.stop(101)
            repo = MovieRepository(db.connection)
            repo.save_movie(Movie(1, "Тест"))
            repo.mark_movies_shown(101, [1])
            repo.write_review(101, 1, 9)
        quiet = redirect_stdout(StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def test_backup(self):
        """Проверяем содержимое копии, пустые таблицы и повторный запуск."""
        self.assertIsNone(reset(self.path, lambda _: "нет"))
        backup = reset(self.path, lambda _: "CLEAR ALL")
        with closing(sqlite3.connect(backup)) as old:
            self.assertEqual(old.execute("SELECT score FROM movie_reviews").fetchone(), (9,))
            self.assertEqual(old.execute("SELECT stopped FROM notification_settings").fetchone(), (1,))
        with closing(Database(str(self.path))) as db:
            MovieRepository(db.connection)
            for name in set(TABLES) - {"movie_answered_commands"}:
                self.assertFalse(db.connection.execute(f"SELECT * FROM {name}").fetchall())
            db.ensure_user(101)
            self.assertTrue(db.user_exists(101))

    def test_failure(self):
        """Сбой на последней таблице отменяет даже первое удаление."""
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TRIGGER broken BEFORE DELETE ON users BEGIN SELECT RAISE(ABORT,'test'); END")
            with self.assertRaises(sqlite3.Error):
                reset(self.path, lambda _: "CLEAR ALL")
            self.assertEqual(conn.execute("SELECT score FROM movie_reviews").fetchone(), (9,))

    def test_wrong_file(self):
        """Смешанную базу с чужими таблицами не очищаем."""
        with closing(sqlite3.connect(self.path)) as conn:
            conn.execute("CREATE TABLE unrelated(id INTEGER)")
        with self.assertRaises(ValueError):
            reset(self.path, lambda _: "CLEAR ALL")
