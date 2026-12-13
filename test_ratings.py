"""Проверка V2.2: от ответа каталога до карточки и обновления старой закладки."""
from unittest import TestCase
from unittest.mock import patch

from core.database import Database
from modules.movies.client import MovieApiClient, movie_from_card
from modules.movies.config import MovieSettings
from modules.movies.formatter import format_card
from modules.movies.models import Movie
from modules.movies.repository import MovieRepository
from test_vk_movies import response


class RatingsTests(TestCase):
    """У разных площадок разные данные, отсутствие одной не должно скрывать остальные."""

    def setUp(self):
        """Все изменения живут в памяти только до завершения теста."""
        self.db = Database(":memory:")
        self.addCleanup(self.db.close)
        self.repo = MovieRepository(self.db.connection)
        self.data = {"id": 42, "name": "Маяк", "movieLength": 112,
                     "rating": {"kp": 7.9, "imdb": 7.5, "tmdb": 7.31},
                     "votes": {"kp": "500", "imdb": 12800, "tmdb": 670}}

    def test_api_to_card(self):
        """Проверяем запрос, запись в SQLite, чтение и вид результата в сообщении."""
        client = MovieApiClient(MovieSettings(api_key="demo"))
        with patch("modules.movies.client.requests.get",
                   return_value=response({"docs": [self.data]})) as get:
            movies = client.ratings_by_id([42])
        self.assertIn("movieLength", get.call_args.kwargs["params"]["selectFields"])
        self.repo.save_movies(movies)
        movie = self.repo.get_movie(42)
        self.assertEqual(movie.rating_tmdb, 7.31)  # Округление только для вывода.
        text = format_card(movie)
        for part in ("112 мин", "КП 7.9 · голосов: 500", "IMDb 7.5 · голосов: 12 800",
                     "TMDB 7.3 · голосов: 670"):
            self.assertIn(part, text)

    def test_missing_and_invalid(self):
        """Невозможные оценки и некорректные счётчики не превращаются в реальные данные."""
        movie = movie_from_card(dict(self.data, movieLength=-1,
                                     rating={"imdb": 8, "tmdb": 11},
                                     votes={"imdb": True, "tmdb": 2**65}))
        self.assertIsNone(movie.duration_minutes)
        self.assertIsNone(movie.votes_tmdb)
        self.assertNotIn("TMDB", format_card(movie))
        self.assertIn("IMDb 8.0 · голосов: нет данных", format_card(movie))

    def test_bookmark_update(self):
        """Ручной запрос не теряет постер, жанры и историю и не создаёт лишний фильм."""
        self.db.ensure_user(101)
        self.repo.add_to_waiting_list(101, Movie(42, "Маяк", genres=["драма"], poster_url="old"))
        self.repo.mark_movies_shown(101, [42])
        self.repo.update_metrics([movie_from_card(self.data), Movie(77, "Другой")])
        self.repo.update_metrics([Movie(42, "Без данных", rating_imdb=8.1)])
        movie, = self.repo.get_waiting_list(101)
        self.assertEqual((movie.rating, movie.rating_imdb, movie.rating_tmdb), (7.9, 8.1, 7.31))
        self.assertEqual((movie.title, movie.poster_url, movie.genres), ("Маяк", "old", ["драма"]))
        self.assertIn(42, self.repo.get_shown_ids(101))
        self.assertIsNone(self.repo.get_movie(77))
