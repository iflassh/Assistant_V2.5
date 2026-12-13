"""Проверки одного пути от события VK до записи в базу. SQLite, обработчик, стратегия и
преобразование Movie настоящие; сеть контролируется тестом. Из корня: python -m unittest -v
test_vk_movies.
"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from modules.movies.commands import register as register_movies
from modules.movies.client import MovieApiClient, MovieApiError, movie_from_card, movies_from_cards
from modules.movies.config import MovieSettings
from modules.movies.repository import MovieRepository
from vk.gateway import run_bot
from vk.handler import DeliveryError, handle_event


def card(number, score, votes=1000):
    """Собирает маленький словарь, похожий на ответ ПоискКино. Числа задаёт тест: так заранее
    известно, какой фильм должен обойти другой.
    """
    return {"id": number, "name": f"Фильм {number}", "type": "movie",
            "rating": {"kp": score}, "votes": {"kp": votes}, "genres": [{"name": "драма"}]}


# Двойная звёздочка при определении функции собирает именованные параметры. В словаре ниже
# **overrides разворачивает их последними и заменяет значения по умолчанию.
def event(user=101, number=1, text="фильм", **overrides):
    """Создаёт входящее событие для личного диалога. Через **overrides можно заменить отдельные
    поля, например out=1, чтобы имитировать исходящее сообщение.
    """
    message = {"peer_id": user, "from_id": user, "conversation_message_id": number,
               "text": text, "out": 0, **overrides}
    return {"type": "message_new", "group_id": 123, "object": {"message": message}}


def response(data, status=200):
    """Создаёт requests.Response в памяти. Тело кодируется в байты из JSON: тестируется
    настоящий разбор .json() и обработка HTTP-статуса, но интернет не требуется.
    """
    result = requests.Response()
    result.status_code = status
    result.encoding = "utf-8"
    # _content — внутреннее поле requests. Его заполняем только в тестовой заготовке;
    # рабочий клиент получает содержимое от сервера.
    result._content = json.dumps(data).encode()
    return result


class MovieFlowTests(unittest.TestCase):
    """Набор проверок стандартной библиотеки unittest. Перед каждым методом test_* запускается
    setUp(), поэтому люди и фильмы из предыдущего теста не влияют на следующий.
    """
    def setUp(self):
        """Создаёт отдельную папку, базу, учебный ключ и имитацию отправителя (Mock), которая
        запоминает вызовы. Подменяет единственный выход к ПоискКино: requests.get в модуле
        клиента.
        """
        # TemporaryDirectory — временная папка. addCleanup выполняет зарегистрированные
        # действия в обратном порядке: сначала закрываем соединение, потом удаляем папку.
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "bot.sqlite")
        self.settings = MovieSettings(api_key="test-key")
        self.open_db()
        self.addCleanup(lambda: self.db.close())
        # Mock не отправляет сообщение: запоминает аргументы вызовов и возвращает 1001,
        # чтобы обработчик увидел подтверждение.
        self.send = Mock(return_value=1001)
        # Вход специально перемешан; 1 и 2 имеют равный рейтинг.
        cards = [card(4, 7.8), card(2, 8.8, 200), card(1, 8.8, 5000),
                 card(3, 8.4), card(1, 8.8, 5000), card(5, 6.6),
                 card(6, 9.9, 3), card(7, 5.0), {"name": "Без ID"}]
        # patch временно заменяет функцию там, где её использует клиент.
        # addCleanup(http.stop) восстанавливает функцию и при неудачном тесте.
        http = patch("modules.movies.client.requests.get", return_value=response({"docs": cards, "hasNext": False}))
        self.http = http.start()
        self.addCleanup(http.stop)

    def open_db(self):
        """Собирает тот же набор компонентов, что main.py, но подставляет тестовую базу и
        настройки. Повторный вызов для того же файла изображает перезапуск процесса.
        """
        self.db = Database(self.path)
        self.repo = MovieRepository(self.db.connection)
        self.client = MovieApiClient(self.settings)
        self.router = CommandRouter()
        register_movies(self.router, self.db, settings=self.settings)

    def handle(self, update, **kwargs):
        """Короткий способ передать одно событие настоящему обработчику и проверить, с какими
        значениями он вызвал тестовую send.
        """
        handle_event(update, self.router, self.db, self.send, **kwargs)

    def test_three_in_rating_order_and_per_user_history(self):
        """Проверяет четыре сообщения: первая тройка по общему баллу, две оставшиеся записи,
        пустая выдача и независимая первая тройка второго человека.
        """
        self.handle(event(text=" ФИЛЬМ "))
        # call_args.args — позиционные аргументы последней отправки. Проверяем адресата и
        # весь текст. У второго фильма КП 8.8, но всего 200 голосов: он уходит во вторую выдачу.
        self.assertEqual(self.send.call_args.args[:2], (101,
                         "Три фильма для тебя:\n1. Фильм 1 — балл бота 7.04\n2. Фильм 3 — балл бота 6.62\n3. Фильм 4 — балл бота 6.58"))
        self.assertEqual(self.repo.get_shown_ids(101), {1, 3, 4})
        self.handle(event(number=2))
        self.assertIn("Новых фильмов нашлось: 2.", self.send.call_args.args[1])
        self.assertEqual(self.repo.get_shown_ids(101), {1, 2, 3, 4, 5})
        self.handle(event(number=3))
        self.assertIn("Пока нет новых", self.send.call_args.args[1])
        # Другой vk_id не наследует историю первого человека, хотя каталог на двоих один.
        self.handle(event(user=202))
        self.assertEqual(self.repo.get_shown_ids(202), {1, 3, 4})
        self.assertEqual(self.send.call_args.args[0], 202)

    def test_failed_send_then_retry_and_duplicate_event(self):
        """Проигрывает сетевую ошибку, ответ без положительного ID и успех. Пока VK не
        подтвердил отправку, история пуста. Затем повтор того же события не вызывает сеть
        или вторую отправку.
        """
        # side_effect задаёт исключение вместо результата. assertRaises проверяет, что
        # ошибка действительно возникла; внутри этого контекста она ожидаема.
        self.send.side_effect = requests.Timeout
        with self.assertRaises(requests.Timeout):
            self.handle(event())
        first_call = self.send.call_args
        self.assertFalse(self.db.already_answered(101, 1))
        self.assertEqual(self.repo.get_shown_ids(101), set())
        self.send.side_effect = None
        self.send.return_value = 0
        with self.assertRaises(DeliveryError):
            self.handle(event())
        self.assertEqual(self.repo.get_shown_ids(101), set())
        self.send.return_value = 43
        self.handle(event())
        # Сравнение включает random_id: при повторной отправке одной команды ключ должен
        # остаться прежним.
        self.assertEqual(self.send.call_args, first_call)
        count = self.http.call_count
        self.handle(event())
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(self.http.call_count, count)
        self.assertEqual(self.repo.get_shown_ids(101), {1, 3, 4})

    def test_cache_and_history_survive_restart(self):
        """Первый запрос наполняет каталог на диске. Затем открываем то же имя базы новым
        соединением и отключаем источник. Бот должен использовать кэш и помнить уже
        отправленные фильмы.
        """
        self.handle(event())
        # Без сохранённого файла тест перезапуска ничего бы не доказал: новый объект
        # Database открывает прежний путь.
        self.db.close()
        self.open_db()
        self.http.side_effect = requests.Timeout
        self.handle(event(number=2))
        last = self.db.connection.execute("SELECT * FROM event_log ORDER BY id DESC").fetchone()
        self.assertEqual((last["data_source"], last["source_error"]), ("sqlite", "Timeout"))
        self.assertIn("1. Фильм 2", self.send.call_args.args[1])
        self.assertNotIn("Фильм 1", self.send.call_args.args[1])
        self.assertEqual(self.repo.get_shown_ids(101), {1, 2, 3, 4, 5})

    def test_unavailable_source_empty_cache(self):
        """Если источник отверг ключ, а локальных карточек ещё нет, отправляем объяснение и не
        придумываем фильмы.
        """
        self.http.return_value = response({"message": "Unauthorized"}, 401)
        self.handle(event())
        self.assertIn("каталог пуст", self.send.call_args.args[1])
        self.assertEqual(self.repo.get_shown_ids(101), set())

    def test_wrong_command_chat_outgoing_and_other_user(self):
        """Набор событий, которые бот обязан пропустить до запроса в ПоискКино. Последняя
        проверка доказывает, что правильная команда разрешённого пользователя всё же
        принимается.
        """
        for update in (event(text="профиль"), event(peer_id=2000000001), event(out=1),
                       event(user=202), {"type": "message_reply"},
                       {"type": "message_new", "object": {}}, event(text=None)):
            self.handle(update, allowed_user_id=101)
        # Проверяем не только отсутствие ответа: для неподходящего события даже не должны
        # запрашиваться фильмы.
        self.send.assert_not_called()
        self.http.assert_not_called()
        self.handle(event(), allowed_user_id=101)
        self.send.assert_called_once()

    def test_cursor_skips_seen_and_uses_documented_fields(self):
        """Первая страница содержит уже показанный фильм, вторая — дубль и новые. Проверяем
        результат, порядок запросов, заголовок и параметры фильмов.
        """
        pages = [response({"docs": [card(1, 8.5)], "next": "page2", "hasNext": True}),
                 response({"docs": [card(2, 8.1)], "hasNext": False}),
                 response({"docs": [card(2, 8.1), card(3, 8)], "hasNext": False})]
        calls = []

        def get_page(url, *, params, headers, timeout):
            """Подмена requests.get: записывает копию параметров на момент запроса и отдаёт
            следующую из заранее подготовленных страниц.
            """
            # dict(params) делает снимок параметров. Клиент потом добавит курсор в свой
            # словарь, но это не изменит уже записанный первый запрос.
            calls.append(dict(params))
            self.assertEqual(url, "https://api.poiskkino.dev/v1.5/movie")
            self.assertEqual(headers["X-API-Key"], "test-key")
            # pop(0) берёт и удаляет первую учебную страницу. Следующему вызову достанется
            # вторая; незапланированный лишний запрос станет заметен.
            return pages.pop(0)

        self.http.side_effect = get_page
        found = self.client.fetch_movies(limit=2, exclude_ids={1})
        self.assertEqual([m.kinopoisk_id for m in found], [2, 3])
        self.assertNotIn("next", calls[0])
        self.assertNotIn("next", calls[1])
        self.assertEqual(calls[2]["next"], "page2")
        self.assertIn("rating", calls[0]["selectFields"])
        self.assertEqual([p["sortField"] for p in calls], ["votes.kp", "votes.imdb", "votes.kp"])
        self.assertNotIn("rating.kp", calls[0])

    def test_incomplete_card_and_unexpected_response(self):
        """Различаем две ошибки по масштабу: отдельную плохую карточку можно пропустить, а
        ответ совсем без списка docs нельзя считать корректной страницей.
        """
        movies = movies_from_cards([None, {}, {"id": 42, "name": " ", "alternativeName": "Дюна",
                                    "rating": None, "votes": {}, "genres": [None], "poster": None}])
        # assertEqual сверяет содержимое, assertIsNone ниже — отсутствие объекта. 0.0
        # означает, что пригодной оценки в карточке не было.
        self.assertEqual([(m.kinopoisk_id, m.title, m.rating) for m in movies], [(42, "Дюна", 0.0)])
        self.assertIsNone(movie_from_card({"id": 42, "name": " "}))
        self.http.return_value = response({"items": []})
        with self.assertRaises(MovieApiError):
            self.client.fetch_movies()

    def test_fill_three_across_pages_only_when_needed(self):
        """Часть первой страницы отсеивается по голосам. Добираем тройку со второй, но третью
        не запрашиваем, чтобы не расходовать лишний запрос.
        """
        self.http.side_effect = [
            response({"docs": [card(1, 8), card(2, 8.5, 1)], "next": "two", "hasNext": True}),
            response({"docs": [card(3, 7.5), card(4, 7.0)], "next": "unused", "hasNext": True}),
        ]
        self.handle(event())
        self.assertEqual(self.repo.get_shown_ids(101), {1, 3, 4})
        self.assertEqual(self.http.call_count, 2)

    def test_bad_event_does_not_stop_next(self):
        """Проверяем настоящий код библиотеки vk-api без связи с VK: заранее задаём ответы
        HTTP. Ожидаем один вызов messages.send, правильный диалог, формат ответа и историю.
        """
        # Подменяем только HTTP. Настоящая библиотека разбирает событие и формирует вызов VK.
        api_replies = [response({"response": {"server": "https://longpoll.test", "key": "test", "ts": "1"}}),
                       response({"response": 321})]
        self.router.register(("сбой",), Mock(side_effect=ValueError("test")))
        broken = event(number=11)
        broken["object"]["message"]["text"] = "сбой"
        updates = response({"ts": "2", "updates": [broken, event()]})
        settings = AppSettings("test-token", 123, 101, self.path, False)
        # patch.object временно заменяет методы HTTP. Ответы идут в порядке вызовов: адрес
        # Long Poll, затем подтверждение отправки.
        with patch.object(requests.Session, "post", side_effect=api_replies) as post, \
             patch.object(requests.Session, "get", side_effect=[updates, KeyboardInterrupt]):
            # KeyboardInterrupt специально завершает бесконечный цикл после одного события.
            # Внутри assertRaises это ожидаемое завершение теста.
            with self.assertRaises(KeyboardInterrupt):
                run_bot(settings, self.router, self.db)
        self.assertFalse(self.db.already_answered(101, 11))
        self.assertTrue(self.db.already_answered(101, 1))
        self.assertEqual(post.call_count, 2)

    def test_sdk_long_poll_to_messages_send(self):
        """Проверяем настоящий код библиотеки vk-api без связи с VK: заранее задаём ответы
        HTTP. Ожидаем один вызов messages.send, правильный диалог, формат ответа и историю.
        """
        # Подменяем только HTTP. Настоящая библиотека разбирает событие и формирует вызов VK.
        api_replies = [response({"response": {"server": "https://longpoll.test", "key": "test", "ts": "1"}}),
                       response({"response": 321})]
        updates = response({"ts": "2", "updates": [event()]})
        settings = AppSettings("test-token", 123, 101, self.path, False)
        # patch.object временно заменяет методы HTTP. Ответы идут в порядке вызовов: адрес
        # Long Poll, затем подтверждение отправки.
        with patch.object(requests.Session, "post", side_effect=api_replies) as post, \
             patch.object(requests.Session, "get", side_effect=[updates, KeyboardInterrupt]):
            # KeyboardInterrupt специально завершает бесконечный цикл после одного события.
            # Внутри assertRaises это ожидаемое завершение теста.
            with self.assertRaises(KeyboardInterrupt):
                run_bot(settings, self.router, self.db)
        self.assertTrue(post.call_args_list[0].args[0].endswith("/groups.getLongPollServer"))
        # Проверяем реальные параметры, собранные библиотекой. Учебные адреса и ключи в
        # этом файле не используются для входа в аккаунт.
        endpoint, payload = post.call_args_list[1].args
        self.assertTrue(endpoint.endswith("/messages.send"))
        self.assertEqual(payload["peer_id"], 101)
        self.assertEqual(payload["v"], "5.199")
        self.assertGreater(payload["random_id"], 0)
        self.assertIn("3. Фильм 4", payload["message"])
        self.assertEqual(self.repo.get_shown_ids(101), {1, 3, 4})


if __name__ == "__main__":
    unittest.main()
