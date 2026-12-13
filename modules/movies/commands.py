"""Регистрирует действия модуля: рекомендации, подробности, новинки и закладки.
Связь с VK остаётся в шлюзе, здесь готовим независимые от транспорта ответы.
"""
from functools import partial
from modules.movies.services.ratings import combined_score
from modules.movies.services.feedback import register_feedback
from modules.movies.services.digital import Digital
from modules.movies.services.new_releases import NewReleasesService
from core.database import Database
from core.router import CommandRouter, Reply
from modules.movies.client import MovieApiClient, MovieApiError
from modules.movies.config import MovieSettings, load_movie_settings
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from modules.movies.services.engine import MovieRecommendationEngine
from modules.movies.services.personal import PersonalStrategy


def format_movies(movies: list[Movie]) -> str:
    """Возвращает готовый текст одной подборки. Не изменяет базу и не отправляет сообщение."""
    if not movies:
        return "Пока нет новых фильмов, которые проходят фильтры подборки."
    heading = "Три фильма для тебя:" if len(movies) == 3 else f"Новых фильмов нашлось: {len(movies)}."
    # enumerate(..., start=1) нумерует названия, :.1f показывает оценку с одним знаком.
    lines = [f"{i}. {m.title} — балл бота {combined_score(m):.2f}" for i, m in enumerate(movies, start=1)]
    return "\n".join([heading, *lines])


class MovieCommands:
    """Собирает компактную подборку и открывает фильм по позиции из этого списка."""

    def __init__(self, engine: MovieRecommendationEngine, repo: MovieRepository, feedback) -> None:
        """Запоминает компоненты, собранные в register(); сети здесь ещё нет."""
        self.feedback = feedback
        self._engine = engine
        self._repo = repo

    def details(self, position, user_id):
        """Дополнительный просмотр не меняет историю рекомендаций."""
        movie = self._repo.by_position(user_id, position)
        if not movie:
            return Reply("Нет такого номера в последней подборке. Напиши «фильм».")
        return self.feedback.card(user_id, movie)

    def prepare(self, user_id: int) -> Reply:
        """Готовит до трёх новых фильмов. Подготовить подборку ещё не значит показать её."""
        def result(text, after_send=None, choices=()):
            """Даже при успешной отправке из кэша сохраняем причину отказа API."""
            return Reply(text, after_send, data_source=self._engine.data_source,
                         source_error=self._engine.source_error, buttons=choices)

        try:
            movies = self._engine.recommend_for_user(user_id, limit=3)
        except MovieApiError:
            # Успешная отправка этого объяснения тоже считается ответом на команду.
            return result("Сейчас не удаётся получить фильмы, а сохранённый каталог пуст. Попробуй позже.")

        text = format_movies(movies)
        if not movies:
            return result(text)
        ids = [movie.kinopoisk_id for movie in movies]

        def remember_movies() -> None:
            """Замыкает user_id и ids именно этого запроса. Вызов произойдёт после ответа VK."""
            self._repo.write_shown_ids(user_id, ids)
            self._repo.write_last_list(user_id, ids)

        # Передаём функцию БЕЗ скобок. Скобки вызвали бы её сейчас, до отправки.
        # На кнопках фиксируем ID: даже когда следующая тройка другая,
        # «Подробнее 2» под старым списком откроет именно прежний второй фильм.
        choices = tuple((f"Подробнее {i}", "movies.open", mid)
                        for i, mid in enumerate(ids, 1))
        return result(text, after_send=remember_movies, choices=choices)


def register(router: CommandRouter, db: Database, *, settings: MovieSettings | None = None) -> None:
    """Подключает фильмы. В демо можно передать учебные настройки без сетевого ключа."""
    if settings is None:
        settings = load_movie_settings()
        if not settings.api_key:
            raise ValueError("Не задан POISK_KINO_API_KEY. Проверь локальный .env.")
    if not (0 <= settings.min_rating <= 10 and 0 <= settings.min_votes <= 2147483647):
        raise ValueError("MIN_RATING: число от 0 до 10; MIN_VOTES: неотрицательное целое.")
    if not (1 <= settings.releases_days <= 90 and 0 <= settings.releases_rating <= 10
            and 0 <= settings.releases_votes <= 2147483647):
        raise ValueError("Проверь RELEASES_DAYS (1–30), RELEASES_RATING (0–10) и RELEASES_VOTES (≥0)")
    if not (1 <= settings.min_minutes <= 600 and 1 <= settings.evening_years <= 150):
        raise ValueError("Проверь MIN_MINUTES (1–600) и EVENING_YEARS (1–150)")
    repo = MovieRepository(db.connection)
    client = MovieApiClient(settings)
    digital = Digital(client, db)
    router.daily_jobs.append(digital)
    feedback = register_feedback(router, repo, db, digital)
    engine = MovieRecommendationEngine(settings, client, repo, db, PersonalStrategy())
    commands = MovieCommands(engine, repo, feedback)
    releases = NewReleasesService(client, repo, db, settings)
    router.register(("новинки", "премьеры", "что вышло недавно", "что вышло недавно?"),
                    releases.prepare, action="movies.new_releases")
    # Одно имя действия и общая история. Таймеру нужна одна карточка, а не три.
    router.scheduled["movies.new_releases"] = (
        releases.refresh, partial(releases.prepare, scheduled=True))
    # partial заранее фиксирует номер; при вызове остаётся передать ID пользователя.
    for position in range(1, 4):
        router.register((f"подробнее {position}",), partial(commands.details, position),
                        action=f"movies.details.{position}")
    router.register(("фильм", "фильмы"), commands.prepare,
                    action="movies.recommend")
