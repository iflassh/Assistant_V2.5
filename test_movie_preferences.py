"""Два коротких теста, с которых начинался разбор жанровой стратегии. Запуск: python
test_movie_preferences.py. Они проверяют результат функции, не открывая ни сеть, ни SQLite.
"""

from modules.movies.models import Movie, MoviePreferences
from modules.movies.services.preferences import GenrePreferenceStrategy

def test_genre_strategy_without_preferences():
    """С пустыми предпочтениями ждём первые два фильма по рейтингу: B (9.0), A (7.6). Третий C
    остаётся за пределом limit=2.
    """
    # Без аргументов MoviePreferences создаёт свой пустой список — это нормальная ситуация
    # для нового человека.
    preferences = MoviePreferences()
    m1 = Movie(kinopoisk_id=1, title="A", rating=7.6, votes=1000, genres=["фантастика", "драма"])
    m2 = Movie(kinopoisk_id=2, title="B", rating=9.0, votes=5000, genres=["фантастика"])
    m3 = Movie(kinopoisk_id=3, title="C", rating=7.5, votes=3000, genres=["фантастика", "драма"])
    strategy = GenrePreferenceStrategy()
    # Передаём три объекта и запрашиваем два. Проверяем одновременно сравнение и
    # ограничение длины.
    result = strategy.pick([m1, m2, m3], preferences, limit=2)
    # Выражение [movie.title for movie in result] оставляет только названия. Так причину
    # ошибки удобно прочитать в PyCharm.
    titles = [movie.title for movie in result]
    # assert остановит тест и покажет фактический порядок из f-строки, только если списки
    # не совпадут.
    assert titles == ["B", "A"], f"Неожиданный порядок фильмов: {titles}"

def test_genre_strategy_order_and_limit():
    """Здесь у A и C по два совпавших жанра, у B одно. Поэтому A и C идут первыми, несмотря на
    более высокий рейтинг B; между A и C определяющим становится рейтинг.
    """
    preferences = MoviePreferences(
        preferred_genres=["фантастика", "драма"]
    )
    m1 = Movie(kinopoisk_id=1, title="A", rating=7.6, votes=1000, genres=["фантастика", "драма"])
    m2 = Movie(kinopoisk_id=2, title="B", rating=9.0, votes=5000, genres=["фантастика"])
    m3 = Movie(kinopoisk_id=3, title="C", rating=7.5, votes=3000, genres=["фантастика", "драма"])
    strategy = GenrePreferenceStrategy()
    result = strategy.pick([m1, m2, m3], preferences, limit=2)
    # Здесь используем похожие карточки, но ожидание уже другое: это проверка влияния
    # предпочтений, а не случайная перестановка данных.
    titles = [movie.title for movie in result]
    assert titles == ["A", "C"], f"Неожиданный порядок фильмов: {titles}"


# При запуске файла напрямую вызываем обе обычные функции вручную. unittest в соседнем
# файле ищет методы класса TestCase; эти две проверки запускаются отдельно.
if __name__ == "__main__":
    test_genre_strategy_order_and_limit()
    test_genre_strategy_without_preferences()
    print("Проверка стратегии пройдена")
