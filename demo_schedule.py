"""Демонстрация расписания за секунды. Ни ключи, ни сеть, ни рабочий файл БД не нужны."""
from contextlib import closing
from datetime import datetime
from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from core.scheduler import LOCAL
from bootstrap import build_scheduler
from modules.movies.commands import register
from modules.movies.config import MovieSettings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository


def main():
    """Прокручивает одно утро с двумя получателями на учебных данных."""
    settings = AppSettings("", 1, None, ":memory:", False, (101, 202))
    with closing(Database(":memory:")) as db:
        router = CommandRouter()
        register(router, db, settings=MovieSettings())
        repo = MovieRepository(db.connection)
        today = datetime(2026, 12, 13, 7, 45, tzinfo=LOCAL)
        repo.replace_releases([Movie(42, "Маяк", "movie", 8.1, 150,
                                     premiere_ru="2026-12-12")], int(today.timestamp()))

        def send(uid, text, random_id, **kwargs):
            """Заменяет VK выводом на экран. Число 15 имитирует подтверждение."""
            print(f"Получатель {uid}: {text}")
            return 15

        timer = build_scheduler(settings, router, db, send)
        print("Пользователь 202:", timer.stop(202).text)
        for h, m in [(7, 44), (7, 45), (7, 59), (8, 0), (8, 1), (8, 20)]:
            if m == 20:
                print("Пересоздаём планировщик с той же базой.")
                timer = build_scheduler(settings, router, db, send)
            print(f"{h:02}:{m:02}")
            timer.clock = lambda: today.replace(hour=h, minute=m)
            timer.tick()
        print("Итоги (0 — каталог):")
        for row in db.connection.execute("SELECT vk_id,status FROM scheduled_runs"):
            print(*row)


if __name__ == "__main__":
    main()
