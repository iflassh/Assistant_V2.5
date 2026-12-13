"""Приёмка V1.7: реальная временная SQLite, вместо обоих API — учебные ответы."""
from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch, MagicMock

from core.database import Database
from core.router import CommandRouter
from modules.movies.client import LOCAL, MovieApiClient, MovieApiError, russian_date
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.repository import MovieRepository
from modules.movies.services.new_releases import NewReleasesService
from test_vk_movies import event, card
from vk.handler import handle_event
from vk.sender import VkSender, download


def premiere(i, age=0, kind="movie"):
    """Создаёт пример ответа API с датой относительно сегодняшнего дня."""
    day = datetime.now(LOCAL).date() - timedelta(days=age)
    return dict(card(i, 8), premiere={"russia": day.isoformat()}, type=kind, year=2026)


class ReleaseTests(unittest.TestCase):
    """Проверяет, как премьеры проходят путь от словаря API до подтверждения."""
    def setUp(self):
        """Создаёт чистую базу и подменяет сетевые страницы перед каждым тестом."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / "db")
        self.settings = MovieSettings(api_key="test")
        self.open_db()
        self.send = Mock(return_value=100)
        patcher = patch.object(MovieApiClient, "_get_page")
        self.page = patcher.start()
        self.addCleanup(patcher.stop)
        self.page.return_value = {"docs": [premiere(i) for i in range(1, 5)]}

    def open_db(self):
        """Открывает тот же файл повторно, чтобы имитировать перезапуск."""
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.repo = MovieRepository(self.db.connection)
        self.router = CommandRouter()
        register(self.router, self.db, settings=self.settings)

    def call(self, text="новинки", n=1, uid=101):
        """Имитирует входящее сообщение и передаёт его настоящему обработчику."""
        handle_event(event(text=text, number=n, user=uid), self.router, self.db, self.send)

    def test_partial_restart(self):
        """После сбоя второй карточки продолжаем с неё, не повторяя первую."""
        self.send.side_effect = [51, TimeoutError, 52, 53]
        with self.assertRaises(TimeoutError):
            self.call()
        self.assertEqual(self.db.delivered_keys(101, "movies.new_releases"), {4})
        self.db.close()
        self.open_db()
        self.call()
        self.call()
        attempts = self.send.call_args_list
        self.assertEqual(len(attempts), 4)
        self.assertEqual(attempts[1], attempts[2])
        self.assertNotEqual(attempts[0].args[2], attempts[1].args[2])
        self.assertEqual(self.db.delivered_keys(101, "movies.new_releases"), {2,3,4})
        self.assertEqual(self.repo.get_shown_ids(101), set())
        self.page.assert_called_once()

    def test_days_quality_series(self):
        """Проверяет границы семи дней, тип, рейтинг, голоса и неполные карточки."""
        self.page.return_value = {"docs": [
            premiere(1,6,"tv-series"), premiere(2,7), premiere(3,-1), card(4,8),
            dict(premiere(5), votes={"kp":99}), dict(premiere(6), rating={"kp":6.9}),
            dict(premiere(7), name=None, alternativeName="Запасное"), None]}
        self.call()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("Сериал", self.send.call_args.args[1])
        self.assertIn("Запасное", self.send.call_args_list[0].args[1])
        self.call(n=2)
        self.assertIn("пока нет", self.send.call_args.args[1])
        self.call(uid=102)
        self.assertEqual(self.send.call_count, 5)
        self.page.assert_called_once()

    def test_genre(self):
        """Проверяет приоритет любимого жанра над более свежей датой."""
        self.db.ensure_user(101)
        self.repo.set_user_genres(101, ["Фантастика"])
        self.page.return_value = {"docs":[premiere(2),dict(premiere(1,3),genres=[{"name":"фантастика"}])]}
        self.call()
        self.assertIn("Фильм 1", self.send.call_args_list[0].args[1])

    def test_details(self):
        """Проверяет сохранение порядка подборки и изоляцию пользователей."""
        self.call("фильм")
        queries = self.page.call_count
        self.assertEqual(queries, 2)  # КП и IMDb
        self.db.close()
        self.open_db()
        self.call("подробнее 2",2)
        self.assertIn("Фильм 2",self.send.call_args.args[1])
        self.call("подробнее 2",3,102)
        self.assertIn("Нет такого",self.send.call_args.args[1])
        self.assertEqual(self.page.call_count, queries)  # «Подробнее» читает только SQLite.

    def test_expired_cache(self):
        """При отказе API устаревшие данные сопровождаются предупреждением."""
        service = NewReleasesService(MovieApiClient(self.settings), self.repo, self.db, self.settings)
        now = datetime.now(LOCAL)
        service.prepare(101,now)
        self.page.side_effect = MovieApiError("test")
        result = service.prepare(101,now+timedelta(hours=7))
        self.assertIn("Каталог от",result.cards[0].text)
        self.assertEqual(result.data_source,"sqlite")

    def test_missing_source(self):
        """При пустом кэше и ошибке источника даём объяснение вместо выдуманных премьер."""
        self.page.side_effect = MovieApiError("test")
        self.call()
        self.assertIn("Не удалось",self.send.call_args.args[1])
        self.assertIsNone(self.repo.refreshed_at())

    def test_cursor(self):
        """Проверяет переход по курсору и удаление дублей между страницами."""
        self.page.side_effect = [{"docs":[premiere(1)],"hasNext":True,"next":"more"},
                                 {"docs":[premiere(1),premiere(2)]}]
        self.call()
        self.assertEqual(self.send.call_count,2)
        self.assertEqual(self.page.call_args.args[0]["next"],"more")

    def test_time(self):
        """Проверяет смену календарной даты в UTC+3 и невозможную дату."""
        self.assertEqual(russian_date("2026-03-01T21:00:00Z"),"2026-03-02")
        self.assertIsNone(russian_date("2026-02-31"))

    def test_poster_fail(self):
        """Недоверенный адрес постера не мешает отправить текст."""
        api = Mock()
        VkSender(api).send(101,"Текст",1,poster="https://invalid.example/file")
        api.method.assert_called_once_with("messages.send",{"peer_id":101,"message":"Текст","random_id":1})

    @patch("vk.sender.requests.post")
    @patch("vk.sender.requests.get")
    def test_upload(self,get,post):
        """Имитирует загрузку фото и тайм-аут отправки без второй копии сообщения."""
        stream = MagicMock(status_code=200)
        stream.iter_content.return_value = [bytes.fromhex("ffd8ff01")]
        get.return_value.__enter__.return_value = stream
        post.return_value.json.return_value = {"server":2,"hash":"h","photo":"p"}
        api = Mock()
        api.method.side_effect = [{"upload_url":"https://upload.example/"},[{"id":5,"owner_id":-2}],TimeoutError]
        with self.assertRaises(TimeoutError):
            VkSender(api).send(101,"Текст",1,poster="https://avatars.mds.yandex.net/picture")
        self.assertEqual(api.method.call_count,3)
        self.assertEqual(api.method.call_args.args[1]["attachment"],"photo-2_5")
