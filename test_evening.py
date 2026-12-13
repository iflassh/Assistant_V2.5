"""Проверки V2.3: числовые примеры, границы фильтров и путь через обе страницы API."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import patch

from modules.movies.client import MovieApiClient
from modules.movies.config import MovieSettings
from modules.movies.models import Movie, MoviePreferences
from modules.movies.services.filters import filter_movies, local_year
from modules.movies.services.preferences import CombinedRatingStrategy
from modules.movies.services.ratings import combined_score
from modules.movies.services.new_releases import select_releases
from test_vk_movies import card


class EveningTests(TestCase):
    """Фиксируем ожидаемое поведение на небольшом понятном каталоге."""

    def setUp(self):
        """При 10 000 голосов КП поправка убирает половину отклонения от 6.5."""
        self.settings = MovieSettings(api_key="demo")
        self.base = Movie(1, "Тест", "movie", 8.5, 10000, ["драма"])

    def test_formula(self):
        """Проверяем отдельно один источник, два с разными весами и все три."""
        self.assertAlmostEqual(combined_score(self.base), 7.2)
        two = replace(self.base, rating_tmdb=5.5, votes_tmdb=1000)
        self.assertAlmostEqual(combined_score(two), 6.95)
        three = replace(two, rating_imdb=7.5, votes_imdb=10000)
        self.assertAlmostEqual(combined_score(three), 7.0)

    def test_missing(self):
        """Без голосов оценку не используем. При отсутствии КП фильм остаётся кандидатом."""
        missing = replace(self.base, votes=0, rating_imdb=9.9)
        self.assertIsNone(combined_score(missing))
        alternative = replace(missing, rating=0, votes_imdb=10000)
        self.assertEqual(filter_movies([missing, alternative], self.settings), [alternative])

    def test_format(self):
        """Неизвестная длительность не спасает короткометражку и не исключает драму."""
        blocked = [replace(self.base, genres=["КОРОТКОМЕТРАЖКА"]),
                   replace(self.base, title="Группа: Концерт в Москве"),
                   replace(self.base, duration_minutes=59), replace(self.base, type="tv-series"),
                   replace(self.base, year=local_year()-21), replace(self.base, year=local_year()+1)]
        ok = [self.base, replace(self.base, type="anime", duration_minutes=60),
              replace(self.base, type="cartoon", year=local_year()-20),
              replace(self.base, genres=["спорт", "драма"])]
        self.assertEqual(filter_movies(blocked + ok, self.settings), ok)

    def test_separate_feeds(self):
        """Порог 60 минут не относится к российским премьерам."""
        short = replace(self.base, duration_minutes=26, premiere_ru="2026-12-01")
        self.assertFalse(filter_movies([short], self.settings))
        self.assertEqual(select_releases([short], [], self.settings, set()), [short])

    def test_consensus(self):
        """Устойчивые оценки могут опередить и малую выборку, и полярные мнения."""
        popular = replace(self.base, rating=8, votes=100000, rating_imdb=8, votes_imdb=100000)
        niche = replace(self.base, kinopoisk_id=2, rating=9.5, votes=200)
        split = replace(popular, kinopoisk_id=3, rating=9.5, rating_imdb=4.5)
        result = CombinedRatingStrategy().pick([niche, split, popular], MoviePreferences(), 1)
        self.assertEqual(result, [popular])

    def test_second_pool(self):
        """Даже при готовой тройке КП смотрим IMDb, убираем дубли и сериальное аниме."""
        first = [card(i, 8) for i in range(1, 4)]
        foreign = dict(card(4, 8), rating={"imdb": 8.5}, votes={"imdb": 100000})
        series = dict(card(5, 9), type="anime", isSeries=True)
        client = MovieApiClient(self.settings)
        with patch.object(client, "_get_page", side_effect=[
                {"docs": first}, {"docs": [first[0], foreign, series]}]):
            pool = client.fetch_movies(needed=3)
        self.assertEqual([m.kinopoisk_id for m in pool], [1, 2, 3, 4])
        self.assertEqual(CombinedRatingStrategy().pick(pool, MoviePreferences())[0].kinopoisk_id, 4)
