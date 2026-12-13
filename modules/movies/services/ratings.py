"""Общий балл вечернего фильма. Никакой сети: расчёт можно повторить на тех же данных."""
from dataclasses import dataclass

from modules.movies.models import Movie

# Стартовые параметры, не результат обучения. При V=M оценка на полпути к базе.
BASE = 6.5
CONFIDENCE = {1: 0.7, 2: 0.9, 3: 1.0}
# Источник: (доля в смеси, M — сила сглаживания в голосах).
SOURCES = {"КП": (0.4, 10_000), "IMDb": (0.4, 10_000), "TMDB": (0.2, 1_000)}


@dataclass(frozen=True)
class Contribution:
    """Слагаемое расчёта. Храним детали, чтобы можно было объяснить выбор бота."""
    name: str
    rating: float
    votes: int
    adjusted: float
    weight: float


def components(movie: Movie) -> list[Contribution]:
    """Без пары «рейтинг и положительное число голосов» источник пропускаем целиком."""
    result = []
    for name, rating, votes in (("КП", movie.rating, movie.votes),
                                ("IMDb", movie.rating_imdb, movie.votes_imdb),
                                ("TMDB", movie.rating_tmdb, movie.votes_tmdb)):
        if not rating or not 0 < rating <= 10 or not votes or votes <= 0:
            continue
        weight, strength = SOURCES[name]
        adjusted = (votes * rating + strength * BASE) / (votes + strength)
        result.append(Contribution(name, rating, votes, adjusted, weight))
    return result


def blend(parts: list[Contribution]) -> float | None:
    """Перераспределяем веса доступных площадок и учитываем число источников."""
    if not parts:
        return None
    # Если остались только КП и IMDb, делим на 0.8: каждый получает половину веса.
    total = sum(p.weight for p in parts)
    mean = sum(p.adjusted * p.weight for p in parts) / total
    # Один источник даёт меньше уверенности. Округление оставляем для сообщения VK.
    return BASE + CONFIDENCE[len(parts)] * (mean - BASE)


def combined_score(movie: Movie) -> float | None:
    """Общий балл без округления или None, если данных нет."""
    return blend(components(movie))


def rank_key(movie: Movie):
    """При равенстве баллов учитываем охват, затем ID для стабильного порядка."""
    parts = components(movie)
    score = blend(parts)
    # Берём максимум, не складывая потенциально пересекающиеся аудитории.
    reach = max((p.votes for p in parts), default=0)
    return (score if score is not None else -1, reach, -movie.kinopoisk_id)
