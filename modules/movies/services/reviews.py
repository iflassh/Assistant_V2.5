"""V2.4: меню личных оценок и история. Одинаковая логика для кнопок и текста."""
from functools import partial

from core.router import Reply


def describe(value):
    """Ноль — это отказ, а не оценка просмотренного фильма."""
    if value is None:
        return "нет оценки"
    return "не интересно" if value == 0 else f"{value}/10"


def menu(mid, current):
    """Верхние кнопки — цифры, ниже действия с текущей записью."""
    options = [(str(i), f"movies.rate.{i}", mid) for i in range(1, 11)]
    options.append(("Не интересно", "movies.ignore", mid))
    if current is not None:
        options.append(("Снять отметку", "movies.clear", mid))
    return tuple(options)


def choose(feedback, action, uid, mid):
    """Проверяем права повторно: старые кнопки тоже могут прийти в чат."""
    repo = feedback.repo
    movie = repo.get_movie(mid)
    if not movie or not feedback.known(uid, mid):
        return Reply("Карточка недоступна. Запроси «фильм» или «новинки».")
    name = f"«{movie.title[:180]}» · ID {mid}"
    if action == "menu":
        old = repo.review(uid, mid)
        return Reply(f"{name}\nСейчас: {describe(old)}. Выбери от 1 до 10.\n"
                     "Новая отметка заменит старую. Закладки сохранятся.",
                     buttons=menu(mid, old), data_source="sqlite")
    # Сохраняем личное решение сразу. Успех доставки ответа — отдельное событие.
    feedback.db.ensure_user(uid)
    repo.write_review(uid, mid, action)
    note = "Отметка снята" if action is None else "Сохранено: " + describe(action)
    return Reply(f"{name}\n{note}.", data_source="sqlite",
                 buttons=(("Оценить заново", "movies.review", mid),
                          ("Мои оценки", "movies.reviews", 1),
                          ("Открыть карточку", "movies.open", mid)))


def page(repo, uid, number=1):
    """Открыть оценку можно даже после десятков новых подборок."""
    rows = repo.reviews(uid)
    if not rows:
        return Reply("Оценок пока нет. Напиши «фильм» → «Подробнее 1» → «Моя оценка».")
    total = (len(rows) + 2) // 3
    number = min(number, total)
    start = (number - 1) * 3
    lines = [f"Мои оценки · {number}/{total}"]
    choices = []
    for i, (mid, title, score) in enumerate(rows[start:start+3], start+1):
        lines.append(f"{i}. {title[:150]} · {describe(score)} · ID {mid}")
        choices.append((f"Изменить №{i}", "movies.review", mid))
    if number > 1:
        choices.append(("Назад", "movies.reviews", number-1))
    if number < total:
        choices.append(("Далее", "movies.reviews", number+1))
    return Reply("\n".join(lines), buttons=tuple(choices), data_source="sqlite")


def register_reviews(router, feedback):
    """Номер оценки зафиксирован в действии, ID фильма передаётся отдельно."""
    listing = partial(page, feedback.repo)
    router.register(("мои оценки", "оценки"), listing, action="movies.my_reviews")
    router.register_button("movies.reviews", "оценки", listing)
    for name, prefix, value in (("review", "оценить", "menu"), ("ignore", "не интересно", 0),
                                ("clear", "снять оценку", None)):
        router.register_button("movies." + name, prefix, partial(choose, feedback, value))
    for score in range(1, 11):
        router.register_button(f"movies.rate.{score}", f"оценка {score}",
                               partial(choose, feedback, score))
