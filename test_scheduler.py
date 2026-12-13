"""Проверки на искусственных часах. Не отправляют реальные сообщения."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from bootstrap import build_scheduler
from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from core.scheduler import LOCAL
from modules.movies.client import MovieApiClient, MovieApiError
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from test_vk_movies import event
from vk.handler import handle_event


class ScheduleTests(unittest.TestCase):
    """Проверки времени, запретов, повторов и частичных отказов рассылки."""
    def setUp(self):
        """Создаёт временную базу и подменяет запрос к каталогу учебными фильмами."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "clock.sqlite")
        self.now = datetime.now(LOCAL).replace(hour=7, minute=45, second=0, microsecond=0)
        self.items = [Movie(i, f"Номер {i}", "movie", 8.0, 300,
                            premiere_ru=self.now.date().isoformat()) for i in range(1,5)]
        fake = patch.object(MovieApiClient, "fetch_releases", return_value=self.items)
        self.fetch = fake.start()
        self.addCleanup(fake.stop)
        self.send = Mock(return_value=25)
        self.start()

    def start(self, users=(101,), allowed=None, hour="08:00"):
        """Собирает бота с тем же файлом базы и заданным кругом получателей."""
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.router = CommandRouter()
        register(self.router, self.db, settings=MovieSettings())
        cfg = AppSettings("", 1, allowed, self.path, False, users, hour)
        self.timer = build_scheduler(cfg, self.router, self.db, self.send)
        self.timer.clock = lambda: self.now

    def tick(self, hour, minute):
        """Переводит учебные часы и выполняет один шаг планировщика."""
        self.now = self.now.replace(hour=hour, minute=minute)
        self.timer.tick()

    def state(self, uid):
        """Читает последнее решение таймера для указанного получателя."""
        return self.db.connection.execute(
            "SELECT status FROM scheduled_runs WHERE vk_id=? ORDER BY day DESC", (uid,)
        ).fetchone()[0]

    def test_timing_restart_and_next_day(self):
        """Проверяет утреннее окно, повторный запуск и новую отправку на следующий день."""
        self.tick(7,44)
        self.fetch.assert_not_called()
        self.tick(7,45)
        self.tick(7,59)
        self.send.assert_not_called()
        self.tick(8,0)
        self.tick(8,1)
        self.db.close()
        self.start()
        self.tick(8,20)
        self.send.assert_called_once()
        self.assertEqual(self.state(101), "sent")
        self.now += timedelta(days=1)
        self.tick(8,20)
        self.tick(8,20)
        self.assertEqual(self.send.call_count, 2)
        self.assertNotEqual(self.send.call_args_list[0], self.send.call_args_list[1])

    def test_late(self):
        """После закрытия окна не загружаем каталог и не тревожим пользователя."""
        self.tick(10,0)
        self.assertEqual(self.state(101), "expired")
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_empty(self):
        """Пустая подборка считается выполненной задачей без сообщения."""
        self.fetch.return_value = []
        self.tick(8,20)
        self.tick(8,20)
        self.assertEqual(self.state(101), "empty")
        self.send.assert_not_called()

    def test_two_users_one_failure(self):
        """Ошибка первого получателя не мешает отправке второму."""
        self.start((101,202))
        self.send.side_effect = [TimeoutError, 52]
        for _ in range(4):
            self.tick(8,20)
        self.fetch.assert_called_once()
        self.assertEqual(self.state(101),"uncertain")
        self.assertEqual(self.state(202),"sent")
        self.assertEqual(self.send.call_count,2)

    def test_allowed(self):
        """Проверяет произвольное время и приоритет ограничения по ID."""
        self.start((101,202),202,"09:30")
        self.tick(9,15)
        self.tick(9,29)
        self.send.assert_not_called()
        self.tick(9,30)
        self.assertEqual(self.send.call_args.args[0],202)

    def test_stop_persists(self):
        """Отказ сохраняется после перезапуска, пока пользователь не отменит его."""
        self.tick(7,45)
        handle_event(event(text="стоп"), self.router, self.db, self.send)
        self.db.close()
        self.start()
        self.tick(8,0)
        self.send.assert_called_once()
        handle_event(event(text="возобновить", number=2), self.router, self.db, self.send)
        self.tick(8,1)
        self.assertEqual(self.state(101),"sent")

    def test_retries_are_shared(self):
        """Одна серия повторных запросов обслуживает всех подписчиков."""
        self.start((101,202))
        self.fetch.side_effect = MovieApiError("test")
        for minute in [0,1,5,6,24,25,26,27]:
            self.tick(8,minute)
        self.assertEqual(self.fetch.call_count,3)
        self.assertEqual(self.state(0),"failed")
        self.send.assert_not_called()

    def test_manual_and_clock(self):
        """Проверяет, что команда не повторяет уже присланную утром премьеру."""
        self.tick(7,45)
        self.tick(8,0)
        handle_event(event(text="новинки"), self.router, self.db, self.send)
        self.assertEqual(self.send.call_count,4)
        self.assertEqual(len({c.args[1] for c in self.send.call_args_list}),4)

    def test_disabled(self):
        """Пустой список получателей отключает и запросы к API, и отправку."""
        self.start(())
        self.tick(8,0)
        self.tick(8,1)
        self.fetch.assert_not_called()
        self.send.assert_not_called()

    def test_idle_long_poll(self):
        """Даже при блокирующем ожидании VK часы вызываются в основном потоке."""
        import threading
        from vk.gateway import listen_with_clock
        blocked, release = threading.Event(), threading.Event()

        def wait_for_vk():
            """Имитирует ожидание сообщения в фоновом потоке."""
            blocked.set()
            release.wait(5)
            return []

        def check_clock():
            """Завершает тест, когда таймер сработал, несмотря на ожидание VK."""
            self.assertTrue(blocked.is_set())
            self.assertEqual(threading.current_thread(), threading.main_thread())
            release.set()
            raise KeyboardInterrupt

        poll = Mock()
        poll.check.side_effect = wait_for_vk
        scheduler = Mock()
        scheduler.tick.side_effect = check_clock
        with self.assertRaises(KeyboardInterrupt):
            listen_with_clock(poll, scheduler, Mock())
        poll.session.close.assert_called_once()
