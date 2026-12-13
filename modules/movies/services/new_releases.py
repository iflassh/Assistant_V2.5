"""Одна лента для всех, выбор и история — личные. Никаких вызовов VK."""
from datetime import datetime, timedelta

from modules.movies.services.feedback import buttons
from modules.movies.services.personal import profile, affinity, normalize
from core.router import Card, Reply
from modules.movies.client import LOCAL, MovieApiError
from modules.movies.formatter import format_card


def select_releases(movies, genres, settings, shown, limit=3, preferences=None):
    """Совпавший жанр даёт преимущество, но не запрещает другие жанры."""
    preferred = {name.casefold() for name in genres}

    def rank(movie):
        """Строит ключ сортировки: совпадение жанра важнее даты, затем рейтинг и голоса."""
        match = any(name.casefold() in preferred for name in movie.genres)
        # Дату премьеры сохраняем приоритетной, вкус уточняет порядок внутри дня.
        bonus = affinity(normalize(movie.genres), preferences) if preferences else 0
        return match, movie.premiere_ru, movie.rating + bonus, movie.votes, movie.kinopoisk_id

    suitable = [m for m in movies if m.kinopoisk_id not in shown
                and m.rating > 0 and m.rating >= settings.releases_rating
                and m.votes >= settings.releases_votes]
    return sorted(suitable, key=rank, reverse=True)[:limit]


class NewReleasesService:
    """Обновляем каталог не чаще раза в шесть часов и при смене дня."""
    def __init__(self, client, repo, db, settings):
        """Получает клиент, хранилища и пороги извне, чтобы их можно было заменить в тесте."""
        self.client, self.repo, self.db, self.settings = client, repo, db, settings

    def refresh(self, now):
        """В тестах можно передать фиксированное время и проверить границы периода."""
        now = now or datetime.now(LOCAL)
        today = now.date()
        stamp = self.repo.refreshed_at()
        updated = datetime.fromtimestamp(stamp, LOCAL) if stamp is not None else None
        source, error, note = "sqlite", None, ""
        if not updated or updated.date() != today or now - updated >= timedelta(hours=6):
            try:
                movies = self.client.fetch_releases(today)
                self.repo.replace_releases(movies, int(now.timestamp()))
                source = "api+sqlite"
            except MovieApiError as exc:
                cause = exc.__cause__ or exc
                status = getattr(getattr(cause, "response", None), "status_code", None)
                error = f"HTTP_{status}" if status else type(cause).__name__
                if not updated:
                    return Reply("Не удалось загрузить премьеры. Попробуй позже.",
                                 data_source="unavailable", source_error=error)
                note = f"Не удалось обновить данные. Каталог от {updated:%d.%m.%Y %H:%M} (МСК)."
        return Reply(note, data_source=source, source_error=error)

    def prepare(self, user_id, now=None, *, scheduled=False):
        """Для утра используем уже обновлённый снимок. Пустую выдачу не рассылаем."""
        now = now or datetime.now(LOCAL)
        today = now.date()
        state = Reply("", data_source="sqlite") if scheduled else self.refresh(now)
        if state.data_source == "unavailable":
            return state
        source, error, note = state.data_source, state.source_error, state.text
        days = self.settings.releases_days
        first = today - timedelta(days=days - 1)
        candidates = self.repo.releases(first.isoformat(), today.isoformat())
        genres = self.repo.get_user_genres(user_id)
        preferences, reviewed = profile(genres, self.repo.signals(user_id))
        shown = self.db.delivered_keys(user_id, "movies.new_releases")
        chosen = select_releases(candidates, genres, self.settings, shown | reviewed,
                                 limit=1 if scheduled else 3, preferences=preferences)
        if not chosen:
            text = f"За последние {days} дн. новых подходящих премьер для тебя пока нет."
            return Reply((text + " " + note).strip(), data_source=source, source_error=error)
        # Карточки по запросу и по расписанию имеют одинаковые кнопки.
        cards = tuple(Card(m.kinopoisk_id, format_card(m, note), m.poster_url,
                           buttons(m, *self.repo.feedback_state(user_id, m.kinopoisk_id)))
                      for m in chosen)
        return Reply("", data_source=source, source_error=error, cards=cards)
