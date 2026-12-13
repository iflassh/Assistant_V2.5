"""Сборка текста не зависит от VK. Незаполненные поля пропускаем."""
from datetime import date
from textwrap import shorten
from modules.movies.models import Movie


def format_card(movie: Movie, note: str = "") -> str:
    """Готовит короткую карточку. Постер передаётся отправителю отдельно."""
    kind = {"tv-series": "Сериал", "movie": "Фильм"}.get(movie.type, "Кино")
    year = f" ({movie.year})" if movie.year else ""
    lines = [f"🎬 {kind} · {movie.title[:250]}{year}"]
    if movie.premiere_ru:
        lines.append(f"Премьера в России: {date.fromisoformat(movie.premiere_ru):%d.%m.%Y}")
    if movie.duration_minutes:
        lines.append(f"⏱ {movie.duration_minutes} мин")
    # Оценку и число голосов всегда показываем от одной и той же площадки.
    for name, rating, votes in (("КП", movie.rating, movie.votes or None),
                                ("IMDb", movie.rating_imdb, movie.votes_imdb),
                                ("TMDB", movie.rating_tmdb, movie.votes_tmdb)):
        if rating:
            count = f"{votes:,}".replace(",", " ") if votes is not None else "нет данных"
            lines.append(f"⭐ {name} {rating:.1f} · голосов: {count}")
    if movie.genres:
        lines.append(movie.genres_as_text()[:180])
    if movie.description:
        lines.append("\n" + shorten(movie.description, width=420, placeholder="…"))
    lines.append(f"ID: {movie.kinopoisk_id}")
    if note:
        lines.append(note)
    return "\n".join(lines)
