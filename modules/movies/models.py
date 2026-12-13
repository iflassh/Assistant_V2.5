"""Внутренний язык модуля фильмов. Карточка API и строка базы могут выглядеть по-разному; обе
превращаются в Movie. MoviePreferences отдельно описывает вкус человека, а не свойства
самого фильма.
"""

from dataclasses import dataclass, field
from typing import List, Optional

# @dataclass генерирует конструктор по полям. Значения можно передавать по имени —
# MoviePreferences(preferred_genres=[...]).
@dataclass
class MoviePreferences:
    """Настройки выбора для модуля фильмов. Например, MoviePreferences(['фантастика']) создаёт
    объект, у которого preferred_genres содержит одно название жанра.
    """
    # default_factory=list означает «вызови list() для каждого нового объекта». Если
    # добавить жанр первому человеку, список второго не изменится.
    preferred_genres: List[str] = field(default_factory=list)
    # Вычисляем при запросе, поэтому исправление оценки сразу меняет следующий подбор.
    genre_weights: dict[str, float] = field(default_factory=dict)


@dataclass
class Movie:
    """Данные одного фильма, уже приведённые к именам нашего проекта. Два обязательных
    аргумента — kinopoisk_id и title; остальные имеют значения по умолчанию.
    """

    kinopoisk_id: int
    title: str
    # unknown поддерживает старые записи, в которых не было типа. Нулевые рейтинг и голоса
    # — запасные значения, проверка качества может их отсеять.
    type: str = "unknown"
    # Для совместимости со стратегиями rating и votes по-прежнему относятся к КП.
    rating: float = 0.0
    votes: int = 0
    genres: List[str] = field(default_factory=list)
    description: str = ""
    poster_url: str = ""
    year: int | None = None
    # Календарная дата России в формате ГГГГ-ММ-ДД. Не подменяем её годом выпуска.
    premiere_ru: str | None = None

    # None означает «источник не сообщил». Для новой площадки это не оценка 0.
    rating_imdb: float | None = None
    votes_imdb: int | None = None
    rating_tmdb: float | None = None
    votes_tmdb: int | None = None
    duration_minutes: int | None = None

    def display_genres(self, limit: int = 2) -> List[str]:
        """Возвращает первые limit жанров для показа. Срез создаёт отдельный список и не
        сокращает исходное поле genres; в базе могут остаться все жанры.
        """
        return self.genres[:limit]

    def genres_as_text(self, limit: int = 2) -> str:
        """Соединяет отображаемые жанры через запятую. Удобно, если понадобится расширенная
        карточка; краткая команда «фильм» сейчас печатает название и рейтинг.
        """
        # join вставляет разделитель только между элементами. Пустой список даёт пустую
        # строку, без лишних запятых.
        return ", ".join(self.display_genres(limit))


if __name__ == "__main__":
    print("--- Тестируем модель Movie ---")
    movie = Movie(
        kinopoisk_id=123,
        title="Интерстеллар",
        rating=8.6,
        votes=500000,
        genres=["фантастика", "драма", "приключения", "детектив"],
    )
    print(f"Все жанры: {movie.genres}")
    print(f"Для показа (2): {movie.display_genres()}")
    print(f"Текстом: {movie.genres_as_text()}")
    preferences = MoviePreferences(["фантастика", "драма"])
    print(preferences.preferred_genres)
