"""Координатор подбора фильмов. Начни с recommend_for_user(): ему передают ID отправителя. Он
собирает данные и вызывает recommend(); тот получает кандидатов, оставляет подходящие и
просит стратегию выбрать лучшие. Отправка остаётся в модуле VK.
"""

from typing import List, Optional, Set
import logging

from core.database import Database
from modules.movies.models import Movie, MoviePreferences
from modules.movies.config import MovieSettings
from modules.movies.client import MovieApiClient, MovieApiError
from modules.movies.repository import MovieRepository
from modules.movies.services.personal import profile
from modules.movies.services.filters import filter_movies
from modules.movies.services.preferences import (
    PreferenceStrategy,
    GenrePreferenceStrategy,
    TopRatedStrategy,
)

logger = logging.getLogger(__name__)


class MovieRecommendationEngine:
    """Получает готовые объекты извне: настройки, клиент, репозиторий, подключение через
    Database и стратегию. Это Dependency Injection — передача зависимостей: при проверке
    можно подменить источник, оставив подбор настоящим.
    """

    def __init__(
        self,
        settings: MovieSettings,
        api_client: MovieApiClient,
        repository: MovieRepository,
        database: Database,
        default_strategy: Optional[PreferenceStrategy] = None,
    ):
        """Запоминает компоненты, которые передал модуль команд или учебный пример. Создание Engine
        само по себе не подбирает фильмы и не отправляет сообщения.
        """
        # self — этот экземпляр Engine. self._repo можно использовать в других его методах;
        # начальный знак _ обозначает внутреннюю деталь.
        # В V1.6 один исполнитель обрабатывает запросы последовательно.
        # Метки последней загрузки нужны для журнала, не влияют на сортировку.
        self.data_source = None
        self.source_error = None
        self._settings = settings
        self._api_client = api_client
        self._repo = repository
        self._db = database
        # Если стратегию не передали, класс выбирает жанровую. Живой VK-бот передаёт
        # PersonalStrategy явно. Запасной вариант — прежняя сортировка КП.
        self._default_strategy = default_strategy or GenrePreferenceStrategy()
        self._fallback_strategy = TopRatedStrategy()

    # ------------------------------------------------------------------
    # Получение кандидатов и подбор
    # ------------------------------------------------------------------

    def recommend(
        self,
        preferences: MoviePreferences,
        limit: int = 3,
        exclude_ids: Optional[Set[int]] = None,
    ) -> List[Movie]:
        """Принимает кинопредпочтения, предел результата и необязательное множество ID для
        исключения. Возвращает до limit объектов Movie. Каталог может пополниться, но
        история отправки здесь не записывается.
        """
        # С нулевым запросом сразу возвращаем пустой список: нет смысла обращаться в сеть
        # или открывать каталог.
        if limit <= 0:
            return []
        raw_movies = self._fetch_movies(exclude_ids, needed=limit)
        if not raw_movies:
            logger.warning("Нет фильмов ни из API, ни из кэша.")
            return []

        # Фильтр качества
        # При чтении проверяем качество повторно: в каталоге могут лежать старые записи, а
        # пороги в .env с тех пор могли измениться.
        clean_movies = filter_movies(raw_movies, self._settings)
        # Исключаем уже показанные
        if exclude_ids:
            # Создаём новый список кандидатов. Фильм убирается только из этой подборки; в
            # общем каталоге он останется для других людей.
            clean_movies = [
                m for m in clean_movies if m.kinopoisk_id not in exclude_ids
            ]

        if not clean_movies:
            logger.warning("После фильтров и исключений фильмов не осталось.")
            return []

        # Основная стратегия, при сбое — запасная
        try:
            recommendations = self._default_strategy.pick(
                clean_movies, preferences, limit=limit
            )
            # Непустой ответ основной стратегии заканчивает работу. При пустом результате
            # или исключении пробуем запасную стратегию ниже.
            if recommendations:
                return recommendations
        except Exception as e:
            # Эта запись помогает отличить сбой алгоритма выбора от сетевой проблемы.
            # Замену алгоритма обрабатываем отдельно от резервного каталога.
            logger.error(f"Ошибка основной стратегии: {e}. Берём запасную.")

        return self._fallback_strategy.pick(clean_movies, preferences, limit=limit)

    # ------------------------------------------------------------------
    # Подбор для одного пользователя VK
    # ------------------------------------------------------------------

    def recommend_for_user(self, vk_id: int, limit: int = 3) -> List[Movie]:
        """Начало подбора для конкретного vk_id. Гарантирует запись в users, читает
        предпочтения и показанные фильмы, затем возвращает результат recommend() модулю команд.
        """
        # 1. Пользователь в БД и предпочтения для подбора фильмов
        # SQL остаётся в Database и MovieRepository. Например, для пользователя 101
        # отдельно читаются его жанры и только его история.
        self._db.ensure_user(vk_id)
        preferences, reviewed = profile(
            self._repo.get_user_genres(vk_id), self._repo.signals(vk_id)
        )

        # 2. История показов → исключаем
        # get_shown_ids() вернёт множество, например {42}. Передаём его аргументом
        # exclude_ids; функция фильтрации качества про историю ничего не знает.
        shown = self._repo.get_shown_ids(vk_id) | reviewed
        # Список получит MovieCommands.prepare(). Подтверждение доставки придёт отдельно.
        return self.recommend(preferences, limit=limit, exclude_ids=shown)

    # ------------------------------------------------------------------
    # Источники данных с деградацией
    # ------------------------------------------------------------------

    def _fetch_movies(self, exclude_ids: Optional[Set[int]], needed: int) -> List[Movie]:
        """Пополняет общий каталог из ПоискКино, затем возвращает весь каталог. При сбое
        источника использует уже сохранённые записи; если кэш пуст, передаёт ошибку выше.
        """
        self.source_error = None
        self.data_source = "api+sqlite"
        try:
            # Нужна тройка, но сравнивать будем до 100 кандидатов плюс каталог.
            movies = self._api_client.fetch_movies(limit=max(100, needed), exclude_ids=exclude_ids, needed=needed)
        except MovieApiError as error:
            cause = error.__cause__ or error
            status = getattr(getattr(cause, "response", None), "status_code", None)
            self.source_error = f"HTTP_{status}" if status else type(cause).__name__
            self.data_source = "sqlite"
            logger.warning("Причина: %s. Проверяю локальный каталог.", self.source_error)
            cached = self._repo.get_catalog()
            if not cached:
                self.data_source = "unavailable"
                # Одинокий raise повторно поднимает то же исключение. Выше обработчик
                # объяснит пользователю, что каталог пуст и источник недоступен.
                raise
            return cached
        self._repo.save_movies(movies)
        # Читаем весь каталог, включая записи с прошлых запросов: подходящим может
        # оказаться и давно сохранённый фильм.
        return self._repo.get_catalog()


# --- Тестовый блок: полный сценарий без реального API ---
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)

    # Фундамент + репозиторий (порядок важен!)
    db = Database(":memory:")
    repo = MovieRepository(db.connection)

    settings = MovieSettings(
        min_rating=6.5, min_votes=100, movies_per_day=3,
        api_key="",
    )
    # Без ключа клиент не обращается в сеть: проверяем подбор из каталога.
    client = MovieApiClient(settings)

    # Наполняем кэш каталога, как будто API раньше работал
    catalog = [
        Movie(kinopoisk_id=1, title="Интерстеллар", rating=8.6, votes=500000, genres=["фантастика", "драма"]),
        Movie(kinopoisk_id=2, title="Дюна", rating=8.0, votes=300000, genres=["фантастика", "приключения"]),
        Movie(kinopoisk_id=3, title="Супер-комедия", rating=9.0, votes=400000, genres=["комедия"]),
        Movie(kinopoisk_id=4, title="Прибытие", rating=7.9, votes=250000, genres=["фантастика", "драма"]),
    ]
    for m in catalog:
        repo.save_movie(m)

    # Пользователь любит фантастику
    db.ensure_user(1)
    repo.set_user_genres(1, ["фантастика"])

    engine = MovieRecommendationEngine(settings, client, repo, db)

    first = engine.recommend_for_user(1, limit=2)
    print("Первая подборка:", [m.title for m in first])
    # Самопроверка имитирует подтверждение отправки вручную. В живом сценарии это действие
    # выполнит функция remember_movies(), когда VK вернёт ID сообщения.
    repo.mark_movies_shown(1, [m.kinopoisk_id for m in first])

    second = engine.recommend_for_user(1, limit=2)
    print("Вторая подборка (показанные исключены):", [m.title for m in second])

    db.close()
    print("✓ Engine с базой работает")
