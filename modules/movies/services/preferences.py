"""Способы ранжировать подходящие фильмы. Стратегия получает готовых кандидатов и
возвращает ограниченный список. История показов и запросы к сети сюда не попадают.
"""

from abc import ABC, abstractmethod
from typing import List
from modules.movies.services.ratings import rank_key
from modules.movies.models import Movie, MoviePreferences


class PreferenceStrategy(ABC):
    """Абстрактный базовый класс (ABC) задаёт общее правило: у каждой конкретной стратегии
    должен быть метод pick() с тем же смыслом входов и выхода.
    """

    # @abstractmethod запрещает создать экземпляр стратегии, которая так и не реализовала
    # pick().
    @abstractmethod
    def pick(self, movies: List[Movie], preferences: MoviePreferences, limit: int = 3) -> List[Movie]:
        """Контракт: на входе фильмы, настройки вкусов и верхняя граница результата; на выходе
        список Movie. Реализация зависит от выбранной стратегии.
        """


class GenrePreferenceStrategy(PreferenceStrategy):
    """Сначала учитывает совпадение жанров, затем рейтинг и число голосов. Фильм без совпадений
    остаётся кандидатом и может попасть в конец подборки.
    """

    def pick(self, movies: List[Movie], preferences: MoviePreferences, limit: int = 3) -> List[Movie]:
        """Получает любимые жанры из MoviePreferences. Если их нет, сортирует только по
        рейтингу. При равном рейтинге в этой ветке сохраняется порядок входных фильмов.
        """
        # set делает множество: повтор одного жанра в предпочтениях не даст фильму лишнее
        # совпадение.
        user_genres = set(preferences.preferred_genres)

        # Graceful degradation: если у пользователя ещё нет жанров,
        # не падаем, а просто показываем лучшее по рейтингу.
        if not user_genres:
            return sorted(movies, key=lambda m: m.rating, reverse=True)[:limit]

        def score(movie: Movie):
            """Возвращает ключ сравнения одного фильма: (число совпадений жанров, рейтинг,
            голоса). Ключи сравниваются слева направо. Это приоритеты, а не сумма баллов.
            """
            # Сколько жанров фильма совпадает с любимыми жанрами пользователя
            # & — пересечение множеств. Если любимые жанры {драма, фантастика}, а у фильма
            # {драма, комедия}, длина пересечения равна 1.
            matches = len(set(movie.genres) & user_genres)
            # Сортируем: сначала по совпадениям, потом по рейтингу, потом по голосам
            return (matches, movie.rating, movie.votes)

        # Передаём функцию score без скобок: sorted сама вызовет её для каждого фильма.
        # reverse=True ставит большие ключи раньше.
        ranked = sorted(movies, key=score, reverse=True)
        # Срез [:limit] берёт первые элементы. Если их меньше, вернётся столько, сколько
        # есть.
        return ranked[:limit]


class TopRatedStrategy(PreferenceStrategy):
    """Прежняя стратегия и запасная в Engine: выше фильм с большим рейтингом.
    При равной оценке предпочтение получает тот, за который больше голосовали.
    """

    def pick(self, movies: List[Movie], preferences: MoviePreferences, limit: int = 3) -> List[Movie]:
        """Возвращает до limit фильмов из уже отобранных кандидатов. Аргумент preferences
        остаётся частью общего контракта, но на порядок в этой стратегии не влияет.
        """
        # lambda — короткая функция, возвращающая пару. Например, (8.5, 800) выше (8.5,
        # 200), а (9.0, 100) выше обеих.
        return sorted(movies, key=lambda m: (m.rating, m.votes), reverse=True)[:limit]


class CombinedRatingStrategy(PreferenceStrategy):
    """Вечерняя тройка V2.3. Личные оценки в формулу пока не включены."""

    def pick(self, movies: List[Movie], preferences: MoviePreferences, limit: int = 3) -> List[Movie]:
        """Сортируем по общему баллу до округления, затем ограничиваем размер ответа."""
        return sorted(movies, key=rank_key, reverse=True)[:max(0, limit)]
