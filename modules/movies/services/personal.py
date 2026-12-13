"""V2.5. Правила личного подбора. Здесь нет сети, SQL или отправки в VK."""
from collections import defaultdict

from modules.movies.models import MoviePreferences
from modules.movies.services.preferences import PreferenceStrategy
from modules.movies.services.ratings import rank_key


def normalize(names):
    """Фантастика и фантастика — один признак. Повторы не добавляют веса."""
    return {name.strip().casefold() for name in names if name.strip()}


def signal(score, cinema):
    """Оценка заменяет ожидание. Отказ от одного фильма слабее плохой оценки."""
    if score is None:
        return 0.4 if cinema else 0.25
    if score == 0:
        return -0.25
    if score in (5, 6):
        return 0.0
    return (score - (6 if score > 6 else 5)) / 4


def profile(genres, rows):
    """Возвращаем профиль и исключения. Не удаляем фильмы из общего каталога."""
    totals = defaultdict(float)
    excluded = set()
    for mid, names, score, cinema in rows:
        if score is not None:
            excluded.add(mid)
        tags = normalize(names)
        for tag in tags:
            # Делим вклад между жанрами, чтобы многожанровый фильм не доминировал.
            totals[tag] += signal(score, cinema) / len(tags)
    for tag in normalize(genres):
        totals[tag] += 1
    # Ограничиваем влияние даже после сотен оценок. Один голос ±1 даёт ±0.4.
    weights = {tag: 0.8 * x / (1 + abs(x)) for tag, x in totals.items() if x}
    return MoviePreferences(genres, weights), excluded


def affinity(tags, preferences):
    """Средняя поправка; незнакомые жанры нейтральны."""
    return sum(preferences.genre_weights.get(t, 0) for t in tags) / max(len(tags), 1)


class PersonalStrategy(PreferenceStrategy):
    """Сначала лучший фильм, затем слегка снижаем приоритет похожих на уже выбранные."""

    def pick(self, movies, preferences, limit=3):
        """Пересчитываем только сходство с выбором, а не рейтинги всех площадок."""
        pool = [(m, normalize(m.genres), rank_key(m)) for m in movies]
        chosen, used = [], []

        def priority(item):
            """Доля общих жанров от 0 до 1. Одинаковые наборы дают штраф 0.18."""
            _, tags, key = item
            similarity = max((len(tags & other) / max(1, len(tags | other))
                              for other in used), default=0)
            return key[0] + affinity(tags, preferences) - 0.18 * similarity, key

        while pool and len(chosen) < limit:
            best = max(pool, key=priority)
            pool.remove(best)
            chosen.append(best[0])
            used.append(best[1])
        return chosen
