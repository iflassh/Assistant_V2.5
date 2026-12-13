"""Два обращения «фильм» без интернета. Запусти python main.py --demo до подключения .env.
Источник карточек и отправка учебные; обработчик, фильтры, стратегия и таблицы работают как
в обычной программе.
"""

from contextlib import closing

from core.database import Database
from core.router import CommandRouter
from modules.movies.client import movies_from_cards
from modules.movies.commands import register as register_movies
from modules.movies.config import MovieSettings
from modules.movies.repository import MovieRepository
from vk.handler import handle_event


def run_demo() -> None:
    """Создаёт шесть учебных карточек и два события с одним автором. После подтверждения первой
    отправки вторая команда должна выдать другую тройку.
    """
    print("Демо: учебный каталог, два пользователя, команды и внутренняя задача. Интернет не нужен.")
    titles = ["Орбита", "Прилив", "Станция", "Линия", "Завтра", "Маяк"]
    ratings = [7.6, 8.8, 8.1, 7.9, 8.4, 8.7]
    # zip соединяет каждое название с его рейтингом. enumerate даёт ID от 1; выражение в
    # квадратных скобках строит новый список карточек.
    cards = [{"id": i, "name": title, "type": "movie", "rating": {"kp": rating},
              "votes": {"kp": 500}, "genres": [{"name": "драма"}]}
             for i, (title, rating) in enumerate(zip(titles, ratings), start=1)]

    # Учебные числа: карточка «Линия» откроется по команде «открыть 4».
    cards[3]["rating"].update(imdb=7.5, tmdb=7.3)
    cards[3]["votes"].update(imdb=12800, tmdb=670)
    cards[3]["movieLength"] = 112

    def show(peer_id: int, text: str, random_id: int, *, poster="", buttons=()) -> int:
        """Заменяет отправку в VK печатью в консоль; возвращает положительный ID. Подпись такая
        же, как у реальной send(), поэтому обработчик подходит обоим режимам.
        """
        if poster:
            print("[Есть постер — без загрузки в демо]")
        print(f"Бот → {peer_id}:\n{text}")
        if buttons:
            print("Кнопки:", " | ".join(label for label, _, _ in buttons))
        return 1  # имитация подтверждения успешной отправки

    # ':memory:' создаёт отдельную базу в оперативной памяти. После закрытия она исчезнет,
    # поэтому демо можно повторять с тем же результатом.
    with closing(Database(":memory:")) as db:
        repo = MovieRepository(db.connection)
        # Используем тот же перевод карточек в Movie, что у клиента API. Загружаем его
        # результат заранее, чтобы проверить путь через локальный каталог.
        repo.save_movies(movies_from_cards(cards))
        settings = MovieSettings()  # нет ключа → читаем предзаполненный кэш
        router = CommandRouter()
        register_movies(router, db, settings=settings)
        # Номер человека один и тот же, номера сообщений — 1 и 2. Поэтому срабатывает
        # исключение показанных фильмов, а не защита от дубля события.
        for number in (1, 2):
            print(f"\nПользователь 101: фильм (команда {number})")
            message = {"peer_id": 101, "from_id": 101, "conversation_message_id": number, "text": "фильм"}
            # show без скобок означает «вот способ отправки». Если бы вызвать её здесь, у
            # обработчика не осталось бы функции для вызова.
            handle_event({"type": "message_new", "object": {"message": message}}, router, db, show)

        # У второго пользователя нет входящего сообщения. Сейчас вместо таймера
        # вручную вызываем ровно тот же сценарий, включая проверку повторов.
        from core.executor import execute
        print("\nВнутренняя задача для 202: две попытки с одним ключом")
        for _ in range(2):
            done = execute(router, db, show, user_id=202, action="movies.recommend",
                           run_key="demo:morning", allowed_user_id=202)
            print("Отправлено" if done else "Повтор пропущен")

        # Дату вычисляем сегодня, чтобы пример работал и через несколько месяцев.
        from datetime import datetime
        from modules.movies.client import LOCAL
        now = datetime.now(LOCAL)
        release = dict(cards[0], id=42, name="Северный маяк", type="tv-series",
                       premiere={"russia": now.date().isoformat()}, year=now.year,
                       poster={"url":"https://example.org/demo.jpg"},
                       description="Смотритель маяка получает послание из прошлого.")
        repo.replace_releases(movies_from_cards([release]), int(now.timestamp()))
        # Здесь 4 — ID фильма «Линия», а не четвёртая позиция в подборке.
        commands = ("открыть 4", "новинки", "новинки", "в закладки 4",
                    "в кино 4", "закладки", "убрать 4", "открыть 4")
        for number, text in enumerate(commands, 3):
            print(f"\nПользователь 101: {text}")
            message = {"peer_id":101, "from_id":101, "conversation_message_id":number, "text":text}
            handle_event({"type":"message_new", "object":{"message":message}}, router, db, show)

        print("\nЖурнал демо (время UTC, отправка учебная):")
        for row in db.connection.execute(
            "SELECT created_at, vk_id, message_id, category, event FROM event_log ORDER BY id"
        ):
            print(f"{row['created_at']} | {row['vk_id']} | msg={row['message_id']} "
                  f"| {row['category']} | {row['event']}")
