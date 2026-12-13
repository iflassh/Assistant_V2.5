"""Сравнение V2.2 и V2.3 на одних данных. Не отправляет сообщения, не пишет в базу."""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3

from config import get_db_path
from modules.movies.config import load_movie_settings
from modules.movies.models import Movie, MoviePreferences
from modules.movies.repository import MovieRepository
from modules.movies.services.filters import content_reason, filter_movies, is_good_quality
from modules.movies.services.preferences import CombinedRatingStrategy, TopRatedStrategy
from modules.movies.services.ratings import combined_score, components


def read_catalog():
    """Открываем файл только на чтение; не создаём пустую базу при ошибке пути."""
    path = Path(get_db_path()).resolve()
    if not path.is_file():
        raise SystemExit("Проверь DB_PATH или запусти python compare_rankings.py --demo")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        if "rating_imdb" not in {r[1] for r in conn.execute("PRAGMA table_info(movies)")}:
            raise SystemExit("Сначала запусти main.py для обновления структуры SQLite.")
        return [MovieRepository.row_to_movie(row) for row in conn.execute("SELECT * FROM movies")]


def examples():
    """Вымышленные карточки демонстрируют три независимые причины изменения порядка."""
    return [
        Movie(1, "Короткий метр", "movie", 9.5, 27000, ["короткометражка"]),
        Movie(2, "Клуб фанатов", "movie", 9.2, 800, ["драма"]),
        Movie(3, "Спорный фильм", "movie", 9.1, 90000, ["драма"],
              rating_imdb=5.5, votes_imdb=120000, rating_tmdb=6, votes_tmdb=6000),
        Movie(4, "Маяк", "movie", 8.2, 80000, ["приключения"],
              rating_imdb=8.1, votes_imdb=90000, rating_tmdb=8, votes_tmdb=12000),
        Movie(5, "Рассвет", "movie", 8.4, 150000, ["фантастика"]),
        Movie(6, "Без оценки КП", "cartoon", genres=["мультфильм"],
              rating_imdb=8, votes_imdb=90000, rating_tmdb=7.8, votes_tmdb=5500),
    ]


def main():
    """Показывает два топа без учёта личной истории. По ID объясняет отдельный результат."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Вместо базы взять учебные данные")
    parser.add_argument("--id", type=int, help="Разобрать один ID из каталога")
    parser.add_argument("--limit", type=int, default=10, help="Длина каждого списка")
    args = parser.parse_args()
    if args.limit <= 0:
        parser.error("Нужен положительный размер списка")
    settings = load_movie_settings()
    movies = examples() if args.demo else read_catalog()
    old = [m for m in movies if m.type in ("movie", "unknown") and m.genres
           and m.rating > 0 and m.rating >= settings.min_rating and m.votes >= settings.min_votes]
    new = filter_movies(movies, settings)
    print(f"Всего: {len(movies)}. Прошли фильтры: раньше {len(old)}, теперь {len(new)}.")
    print("Число источников с голосами:", {n: sum(len(components(m)) == n for m in movies)
                                             for n in range(4)})
    for name, strategy, pool in (("V2.2 · КП", TopRatedStrategy(), old),
                                 ("V2.3 · балл бота", CombinedRatingStrategy(), new)):
        print("\n" + name)
        for i, movie in enumerate(strategy.pick(pool, MoviePreferences(), args.limit), 1):
            score = movie.rating if pool is old else combined_score(movie)
            print(f"{i:2}. {score:.2f}  {movie.title}  · ID {movie.kinopoisk_id}")
    if args.id is not None:
        movie = next((m for m in movies if m.kinopoisk_id == args.id), None)
        if not movie:
            raise SystemExit("Такого ID нет в этом каталоге.")
        print("\n" + movie.title)
        for part in components(movie):
            print(f"{part.name}: {part.rating} при {part.votes} голосах → {part.adjusted:.3f}")
        score = combined_score(movie)
        print(f"Балл: {score:.3f}" if score is not None else "Нет оценок с голосами")
        reason = content_reason(movie, settings)
        if not reason and not is_good_quality(movie, settings):
            reason = "недостаточно голосов или низкий общий балл"
        print(reason or "Проходит фильтры. История показов здесь не учитывается.")


if __name__ == "__main__":
    main()
