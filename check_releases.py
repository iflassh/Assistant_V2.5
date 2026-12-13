"""Проверка настоящих премьер без отправки VK и без изменения базы."""
from datetime import datetime, timedelta
from modules.movies.client import LOCAL, MovieApiClient, MovieApiError
from modules.movies.config import load_movie_settings
from modules.movies.services.new_releases import select_releases
from vk.sender import POSTER_HOSTS
from urllib.parse import urlsplit


def main():
    """Показывает статистику настоящего API без записи в базу и без сообщений VK."""
    settings = load_movie_settings()
    if not settings.api_key:
        print("Проверь POISK_KINO_API_KEY в .env")
        return 1
    today = datetime.now(LOCAL).date()
    try:
        movies = MovieApiClient(settings).fetch_releases(today)
    except MovieApiError as error:
        print("Ошибка:", error, type(error.__cause__).__name__)
        return 1
    first = today - timedelta(days=settings.releases_days-1)
    recent = [m for m in movies if m.premiere_ru >= first.isoformat()]
    print("За 30 дней с российской датой:",len(movies))
    print("Из них сериалов:",sum(m.type=="tv-series" for m in movies))
    print("В выбранном окне:",len(recent))
    print("После проверки рейтинга и голосов:",
          len(select_releases(recent, [], settings, set(), limit=len(recent))))
    print("С постером на знакомом сервере:",
          sum(urlsplit(m.poster_url).hostname in POSTER_HOSTS for m in recent))
    for movie in recent[:3]:
        print(movie.title, movie.type, movie.premiere_ru, movie.rating, movie.votes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
