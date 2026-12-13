"""Личные закладки и интерес к кино. Сервис не отправляет сообщения сам."""
from core.router import Reply
from modules.movies.services.ratings import combined_score, components
from modules.movies.formatter import format_card


def buttons(movie, saved=False, interested=False):
    """Фиксируем ID, а не место в выдаче. Кнопки задают явное состояние, не переключатель."""
    mid = movie.kinopoisk_id
    items = [("Убрать из закладок", "movies.remove", mid) if saved
             else ("В закладки и следить", "movies.save", mid)]
    # Желание увидеть фильм на большом экране не доказывает наличие сеансов.
    if movie.type == "movie":
        items.append(("Отменить интерес", "movies.undo", mid) if interested
                     else ("Хочу посмотреть в кино", "movies.cinema", mid))
    items.append(("Моя оценка", "movies.review", mid))
    items.append(("Мои закладки", "movies.page", 1))
    return tuple(items)


class Feedback:
    """Сначала проверяет связь фильма с пользователем, затем сохраняет решение в SQLite."""

    def __init__(self, repo, db, digital):
        """Общий журнал показов премьер и каталог находятся в разных слоях."""
        self.repo, self.db, self.digital = repo, db, digital

    def choices(self, uid, movie):
        """Старые закладки не подписываем автоматически: предложим отдельную кнопку."""
        mid = movie.kinopoisk_id
        saved, interested = self.repo.feedback_state(uid, mid)
        items = buttons(movie, saved, interested)
        if saved:
            row = self.digital.store.watch(uid, mid)
            if not row:
                items += (("Следить за выходом", "movies.watch", mid),)
            elif row["state"] != "sent":
                items += (("Не отслеживать", "movies.unwatch", mid),)
        return items

    def card(self, uid, movie):
        """У пользователя с закладкой показываем ещё и состояние наблюдения."""
        score = combined_score(movie)
        note = "" if score is None else f"Балл бота: {score:.2f}/10 · источников: {len(components(movie))}"
        text = format_card(movie, note)
        mid = movie.kinopoisk_id
        from modules.movies.services.reviews import describe
        text += f"\nМоя оценка: {describe(self.repo.review(uid, mid))}"
        if self.repo.feedback_state(uid, mid)[0]:
            text += "\n" + self.digital.status(uid, mid)
        return Reply(text, poster=movie.poster_url, data_source="sqlite",
                     buttons=self.choices(uid, movie))

    def known(self, uid, mid):
        """Принимаем действия только по своим фильмам, включая старые оценки."""
        return (any(self.repo.feedback_state(uid, mid)) or self.repo.review(uid, mid) is not None
                or mid in self.repo.get_shown_ids(uid)
                or mid in self.db.delivered_keys(uid, "movies.new_releases"))

    def change(self, action, uid, mid):
        """Не даём изменить произвольную запись только по подставленному ID."""
        movie = self.repo.get_movie(mid)
        saved, interested = self.repo.feedback_state(uid, mid)
        if not movie or not self.known(uid, mid):
            return Reply("Карточка недоступна. Запроси «фильм» или «новинки».")
        if action == "open":
            return self.card(uid, movie)
        # Согласие не зависит от того, дошло ли ответное «Сохранено».
        self.db.ensure_user(uid)
        after_send = None
        note = ""
        if action == "save":
            if not saved:
                self.repo.add_to_waiting_list(uid, movie)
                note, after_send = self.digital.start(uid, mid)
            result = "Уже в закладках" if saved else "Добавлено в закладки"
        elif action == "watch" and saved:
            note, after_send = self.digital.start(uid, mid)
            result = "Закладка"
        elif action == "unwatch" and saved:
            self.digital.store.stop(uid, mid)
            result = "Наблюдение отключено"
        elif action == "remove":
            self.repo.remove_from_waiting_list(uid, mid)
            result = "Убрано из закладок" if saved else "Уже нет в закладках"
        elif action in ("cinema", "undo") and movie.type == "movie":
            enabled = action == "cinema"
            self.repo.set_interest(uid, mid, enabled)
            result = "Отмечено: хочу в кино" if enabled else "Отметка интереса снята"
        else:
            return Reply("Для этой карточки действие недоступно.")
        text = f"{result}: {movie.title[:200]}."
        return Reply(text + ("\n" + note if note else ""), after_send=after_send,
                     buttons=self.choices(uid, movie))

    def page(self, uid, number=1):
        """Три закладки на страницу и переходы по списку. Выбор опирается на ID."""
        movies = self.repo.get_waiting_list(uid)
        if not movies:
            return Reply("Закладок пока нет. Открой «новинки» или «подробнее 1» после команды «фильм».")
        pages = (len(movies) + 2) // 3
        number = min(number, pages)
        offset = (number - 1) * 3
        lines = [f"Мои закладки · {number}/{pages}"]
        choices = []
        for index, movie in enumerate(movies[offset:offset+3], offset+1):
            mid = movie.kinopoisk_id
            lines.append(f"{index}. {movie.title[:160]} · ID {mid}")
            choices.append((f"Открыть №{index}", "movies.open", mid))
        if number > 1:
            choices.append(("Назад", "movies.page", number-1))
        if number < pages:
            choices.append(("Далее", "movies.page", number+1))
        lines.append("Для удаления открой карточку или напиши «убрать ID».")
        return Reply("\n".join(lines), buttons=tuple(choices))


def register_feedback(router, repo, db, digital):
    """Связывает кнопки и запасные текстовые команды с одними обработчиками."""
    from functools import partial
    service = Feedback(repo, db, digital)
    router.register(("закладки", "мои закладки"), service.page, action="movies.bookmarks")
    router.register_button("movies.page", "закладки", service.page)
    for action, prefix in (("save", "в закладки"), ("remove", "убрать"),
                           ("cinema", "в кино"), ("undo", "отменить интерес"),
                           ("watch", "следить"), ("unwatch", "не следить"),
                           ("open", "открыть")):
        router.register_button("movies." + action, prefix, partial(service.change, action))
    from modules.movies.services.reviews import register_reviews
    register_reviews(router, service)
    return service
