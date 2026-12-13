"""Проверка оценок ПоискКино. Без --update не открывает SQLite и ничего не отправляет в VK."""
import argparse
from contextlib import closing
from pathlib import Path

from config import get_db_path
from core.database import Database
from modules.movies.client import MovieApiClient, MovieApiError
from modules.movies.config import load_movie_settings
from modules.movies.formatter import format_card
from modules.movies.repository import MovieRepository


def main():
    """Проверяет до 20 ID за один запрос. По желанию дополняет старые карточки."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="+", type=int, help="ID фильмов из карточек через пробел")
    parser.add_argument("--update", action="store_true", help="Обновить данные в существующей базе")
    args = parser.parse_args()
    ids = list(dict.fromkeys(args.ids))  # Удаляем повторяющиеся ID с сохранением порядка.
    if len(ids) > 20 or not all(0 < mid < 2**63 for mid in ids):
        parser.error("Укажи от 1 до 20 положительных ID.")
    settings = load_movie_settings()
    if not settings.api_key:
        parser.error("Проверь POISK_KINO_API_KEY в .env.")
    if args.update and not Path(get_db_path()).is_file():
        parser.error("Файл базы не найден. Проверь DB_PATH.")
    try:
        movies = MovieApiClient(settings).ratings_by_id(ids)
    except MovieApiError as error:
        raise SystemExit(f"{error} ({type(error.__cause__).__name__})") from None

    # Печатаем именно ответ API, а не значения от предыдущей загрузки из SQLite.
    found = {movie.kinopoisk_id: movie for movie in movies}
    for mid in ids:
        movie = found.get(mid)
        print(format_card(movie) if movie else f"ID {mid}: карточка не получена.")
        print()
    if args.update:
        with closing(Database(get_db_path())) as db:
            count = MovieRepository(db.connection).update_metrics(found.values())
            print(f"Обработано существующих карточек: {count}.")


if __name__ == "__main__":
    main()
