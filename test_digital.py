"""Проверки цифровой подписки без интернета, с управляемыми часами и настоящей SQLite."""
from datetime import datetime, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from bootstrap import build_scheduler
from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from core.scheduler import LOCAL
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from modules.movies.services.digital import describe
from test_vk_movies import event, response
from vk.handler import handle_event


class DigitalTests(TestCase):
    """Тестируем от входящего события до подтверждения доставки."""

    def setUp(self):
        """Создаём двух пользователей, видевших один фильм, но не подписанных на него."""
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.router = CommandRouter()
        register(self.router, self.db, settings=MovieSettings(api_key="demo"))
        self.repo = MovieRepository(self.db.connection)
        self.repo.save_movie(Movie(42, "Маяк", "movie"))
        for uid in (101, 202):
            self.db.ensure_user(uid)
            self.repo.mark_movies_shown(uid, [42])
        self.now = datetime(2026, 12, 12, 8, tzinfo=LOCAL)
        self.send = Mock(return_value=25)
        self.timer = build_scheduler(AppSettings("", 1, None, "test", False, (101, 202)),
                                     self.router, self.db, self.send)
        self.timer.clock = lambda: self.now
        self.job = self.router.daily_jobs[0]
        self.store = self.job.store
        self.job.client.fetch_releases = Mock(return_value=[])
        self.date = None
        self.option = None
        network = patch("modules.movies.client.requests.get", side_effect=self.http)
        self.get = network.start()
        self.addCleanup(network.stop)

    def http(self, url, params, **kwargs):
        """Подмена только сети: клиент сам разберёт JSON и ошибки HTTP."""
        if url.endswith("/view-option"):
            self.assertEqual(params["movieId"], [42])
            return response({"docs": [{"movieId": 42, "viewOption": self.option}]})
        self.assertEqual(params["id"], [42])
        return response({"docs": [{"id": 42, "premiere": {"digital": self.date}}]})

    def command(self, text="в закладки 42", uid=101, number=1):
        """Выполняем команду через обработчик VK с заданным номером сообщения."""
        handle_event(event(uid, number, text), self.router, self.db, self.send)

    def morning(self, days=1):
        """Новый день, несколько проходов планировщика на случай очереди."""
        self.now += timedelta(days=days)
        for _ in range(6):
            self.timer.tick()

    def test_move_and_share(self):
        """Закладка старше месяца, перенос и одна загрузка на двоих."""
        self.command()
        self.command(uid=202)
        self.assertEqual(self.get.call_count, 2)
        self.send.reset_mock()
        self.date = "2027-01-14"
        self.morning(32)
        self.date = "2027-01-15"
        self.morning()
        self.send.assert_not_called()
        self.morning()
        self.morning()
        self.assertEqual([c.args[0] for c in self.send.call_args_list], [101, 202])
        self.assertEqual(self.get.call_count, 8)
        self.assertIsNotNone(self.store.watch(101, 42)["confirmed_at"])
        self.assertTrue(self.repo.feedback_state(101, 42)[0])

    def test_ready_on_save(self):
        """Предложение без даты отображается сразу, без второго сообщения утром."""
        self.option = {"purchasabilityStatus": "PURCHASABLE", "monetizationModels": ["TVOD"]}
        self.command()
        self.assertIn("аренда", self.send.call_args.args[1])
        self.morning()
        self.send.assert_called_once()

    def test_legacy_and_remove(self):
        """Старые закладки молчат. Явное согласие включает, удаление отменяет."""
        self.repo.add_to_waiting_list(101, self.repo.get_movie(42))
        self.morning()
        self.get.assert_not_called()
        self.command("следить 42")
        self.assertIsNotNone(self.store.watch(101, 42))
        self.command("убрать 42", number=2)
        self.assertIsNone(self.store.watch(101, 42))

    def test_stop(self):
        """Персональный запрет важнее наличия подписки."""
        self.command()
        self.command("стоп", number=2)
        self.date = "2026-12-10"
        self.send.reset_mock()
        self.morning()
        self.send.assert_not_called()
        self.command("возобновить", number=3)
        self.morning()
        self.assertEqual(self.store.watch(101, 42)["state"], "sent")

    def test_timeout(self):
        """Вчерашняя дата не используется при сбое, неясный ответ VK не дублируется."""
        self.date = "2026-12-13"
        self.command()
        self.send.reset_mock()
        self.get.side_effect = requests.Timeout()
        self.morning()
        self.send.assert_not_called()
        self.get.side_effect = self.http
        self.send.side_effect = TimeoutError()
        self.now += timedelta(minutes=16)
        self.morning(0)
        self.morning()
        self.send.assert_called_once()
        self.assertEqual(self.store.watch(101, 42)["state"], "uncertain")

    def test_dates(self):
        """Смена суток в Волгограде, недостоверные данные и предзаказ."""
        for raw in ("2026-12-12T22:30:00Z", "2026-12-15", "не дата", None):
            self.assertFalse(describe("2026-12-12", raw, {"monetizationModels": ["EST"]})[1])

    def test_limit(self):
        """HTTP 429 останавливает запросы до следующего дня."""
        self.get.side_effect = None
        self.get.return_value = response({}, 429)
        self.command()
        self.now += timedelta(minutes=20)
        self.morning(0)
        self.get.assert_called_once()
        self.assertEqual(self.store.watch(101, 42)["state"], "waiting")
