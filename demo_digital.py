"""Три учебных утра за секунду. Внешние запросы и VK заменены локальными примерами."""
from datetime import datetime, timedelta
from unittest.mock import patch

from bootstrap import build_scheduler
from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from core.scheduler import LOCAL
from modules.movies.client import MovieApiClient
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from vk.handler import handle_event


def demo():
    """Показывает полный путь от команды до единственного уведомления в день релиза."""
    db = Database(":memory:")
    router = CommandRouter()
    register(router, db, settings=MovieSettings())
    repo = MovieRepository(db.connection)
    db.ensure_user(101)
    repo.save_movie(Movie(42, "Маяк у Волги", "movie"))
    repo.mark_movies_shown(101, [42])

    def send(uid, text, random_id, **kwargs):
        """Печатаем сообщение вместо отправки. Число имитирует подтверждение от VK."""
        print(f"Бот → {uid}: {text}")
        return 25

    timer = build_scheduler(AppSettings("", 1, None, ":memory:", False, (101,)), router, db, send)
    now = datetime(2026, 12, 12, 8, tzinfo=LOCAL)
    timer.clock = lambda: now
    # Меняем только ответы внешнего источника. Решение об отправке принимает реальный код.
    with patch.object(MovieApiClient, "fetch_releases", return_value=[]), \
         patch.object(MovieApiClient, "viewing_options", return_value=[]), \
         patch.object(MovieApiClient, "digital_dates") as dates:
        dates.return_value = [{"id": 42}]
        msg = {"peer_id": 101, "from_id": 101, "conversation_message_id": 1, "text": "в закладки 42"}
        handle_event({"type": "message_new", "object": {"message": msg}}, router, db, send)
        for day in (13, 14, 15):
            now += timedelta(days=1)
            print(f"Утро {now.date()}: источник указывает 14 декабря.")
            dates.return_value = [{"id": 42, "premiere": {"digital": "2026-12-14"}}]
            # В рабочем режиме между шагами бот успевает обработать команды VK.
            for _ in range(4):
                timer.tick()
    db.close()


if __name__ == "__main__":
    demo()
