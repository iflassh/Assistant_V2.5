"""Проверки качества фильмов. Эти функции не вызывают API, не открывают SQLite и не меняют
исходный список. Их используют и клиент при просмотре страниц, и Engine при чтении каталога.
"""

import re
from datetime import datetime, timedelta, timezone
from typing import List
from modules.movies.models import Movie
from modules.movies.config import MovieSettings
from modules.movies.services.ratings import blend, components

# Не исключаем жанры «музыка» и «спорт»: это могут быть художественные фильмы.
BLOCKED = {"короткометражка", "короткометражный", "концерт", "клип",
           "музыкальный клип", "спортивная трансляция", "видео", "ток-шоу", "реальное тв"}
SPECIAL = re.compile(r"\b(концерт|фильм-концерт|музыкальный клип|спортивная трансляция|"
                     r"live in|live at|in concert|official music video)\b", re.I)


def local_year():
    """Один календарный год для API и сохранённого каталога, по Волгограду."""
    return datetime.now(timezone(timedelta(hours=3))).year


def content_reason(movie: Movie, settings: MovieSettings) -> str:
    """Пустая строка — формат подходит. Неизвестная длительность не равна нулю."""
    if movie.type not in ("movie", "cartoon", "anime", "unknown"):
        return "не формат отдельного фильма"
    year = local_year()
    if movie.year and not year - settings.evening_years <= movie.year <= year:
        return "год вне диапазона"
    if movie.duration_minutes is not None and movie.duration_minutes < settings.min_minutes:
        return "слишком короткий"
    genres = {g.strip().casefold() for g in movie.genres if g.strip()}
    if not genres:
        return "нет жанров"
    excluded = genres & BLOCKED
    if excluded:
        return "исключённый жанр: " + ", ".join(sorted(excluded))
    marker = SPECIAL.search(movie.title)
    if marker:
        return "признак в названии: " + marker.group()
    if not settings.allow_documentaries and "документальный" in genres:
        return "документальные отключены"
    return ""


def is_good_quality(movie: Movie, settings: MovieSettings) -> bool:
    """Минимум голосов нужен хотя бы на одной площадке. Порог оценки общий."""
    parts = components(movie)
    score = blend(parts)
    return (score is not None and score >= settings.min_rating
            and any(p.votes >= settings.min_votes for p in parts))


def filter_movies(movies: List[Movie], settings: MovieSettings) -> List[Movie]:
    """При загрузке и при работе без сети применяем одинаковые фильтры."""
    return [m for m in movies if not content_reason(m, settings) and is_good_quality(m, settings)]


# Самопроверка из корня: python -m modules.movies.services.filters
if __name__ == "__main__":
    print("--- Тестируем фильтры ---")

    # Создаем фейковые настройки
    fake_settings = MovieSettings(
        min_rating=6.5,
        min_votes=100,
        movies_per_day=3,
        api_key="test",
        base_url="test"
    )

    # Создаем 3 тестовых фильма
    movie_1 = Movie(kinopoisk_id=1, title="Хороший фильм", rating=8.0, votes=5000, genres=["драма"])
    movie_2 = Movie(kinopoisk_id=2, title="Плохой рейтинг", rating=4.0, votes=5000, genres=["комедия"])  # Отсеется
    movie_3 = Movie(kinopoisk_id=3, title="Мало голосов", rating=9.0, votes=5, genres=["ужасы"])  # Отсеется

    raw_movies = [movie_1, movie_2, movie_3]

    # Применяем фильтр
    result = filter_movies(raw_movies, fake_settings)

    print(f"Было фильмов: {len(raw_movies)}")
    print(f"Стало фильмов: {len(result)}")
    if result:
        print(f"Остался только: {result[0].title}")
