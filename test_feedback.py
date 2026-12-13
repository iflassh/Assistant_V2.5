"""Проверки кнопок без подключения к VK: реальные клавиатура и SQLite, имитация сети."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from core.database import Database
from core.router import CommandRouter
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.repository import MovieRepository
from modules.movies.models import Movie
from test_vk_movies import event
from vk.handler import handle_event
from vk.keyboards import keyboard


class FeedbackTests(unittest.TestCase):
    """Каждый тест начинает с четырёх фильмов и одного сериала у пользователя 101."""

    def setUp(self):
        """Временная база нужна, чтобы не менять историю настоящих пользователей."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "test.sqlite")
        self.db = Database(self.path)
        self.addCleanup(lambda: self.db.close())
        self.repo = MovieRepository(self.db.connection)
        self.router = CommandRouter()
        register(self.router, self.db, settings=MovieSettings(api_key="test"))
        self.send = Mock(return_value=25)
        self.db.ensure_user(101)
        with self.db.connection:
            self.repo.save_movies([Movie(i, f"Фильм {i}", "movie" if i < 5 else "tv-series",
                                         8, 500, ["драма"]) for i in range(1, 6)])
            self.repo.mark_movies_shown(101, [1, 2, 3, 4, 5])
            self.repo.write_last_list(101, [1, 2])

    def message(self, number, text, **fields):
        """Имитируем сообщение пользователя, сохраняя настоящий путь через обработчик."""
        handle_event(event(number=number, text=text, **fields), self.router, self.db, self.send)

    def test_old_card(self):
        """Даже после смены подборки старая кнопка добавляет именно первый фильм."""
        self.message(1, "подробнее 1")
        layout = json.loads(keyboard(self.send.call_args.kwargs["buttons"]))
        payload = layout["buttons"][0][0]["action"]["payload"]
        self.repo.write_last_list(101, [2, 3])
        for number in (2, 3):
            self.message(number, "В закладки", payload=payload)
        self.assertEqual([m.kinopoisk_id for m in self.repo.get_waiting_list(101)], [1])

    def test_independent(self):
        """Отмена закладки не отменяет интерес, а отмена интереса снимает его."""
        self.message(1, "в закладки 2")
        self.message(2, "в кино 2")
        self.assertEqual(self.repo.feedback_state(101, 2), (True, True))
        self.message(3, "убрать 2")
        self.assertEqual(self.repo.feedback_state(101, 2), (False, True))
        self.message(4, "отменить интерес 2")
        self.assertEqual(self.repo.feedback_state(101, 2), (False, False))

    def test_invalid(self):
        """Чужая карточка и повреждённое нажатие не меняют базу."""
        self.message(1, "в закладки 1", user=202)
        self.message(2, "в закладки 1", payload="{")
        for uid in (101, 202):
            self.assertEqual(self.repo.feedback_state(uid, 1), (False, False))

    def test_restart(self):
        """Даже если подтверждение не отправилось, выбор переживает перезапуск."""
        self.send.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.message(1, "в закладки 2")
        self.db.close()
        self.db = Database(self.path)
        repo = MovieRepository(self.db.connection)
        self.assertEqual(repo.feedback_state(101, 2), (True, False))

    def test_pages_and_series(self):
        """У сериала нет кнопки кино, у длинного списка есть вторая страница."""
        self.message(1, "открыть 5")
        self.assertNotIn("movies.cinema", [b[1] for b in self.send.call_args.kwargs["buttons"]])
        for i in range(1, 5):
            self.message(i+1, f"в закладки {i}")
        self.message(6, "мои закладки")
        self.assertIn(("Далее", "movies.page", 2), self.send.call_args.kwargs["buttons"])
        self.message(7, "закладки 2")
        self.assertIn("2/2", self.send.call_args.args[1])
