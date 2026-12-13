"""Цифровые премьеры: проверяем свежие данные и уведомляем только подписчиков."""
from datetime import datetime
from functools import partial

from core.events import EventType
from core.executor import execute
from core.router import Reply
from modules.movies.client import LOCAL, MovieApiError, russian_date
from modules.movies.digital_store import DigitalStore

ACTION = "movies.digital"


def describe(day, raw_date, option):
    """Возвращает текст и признак готовности. Одной ссылки на площадку недостаточно."""
    date = russian_date(raw_date)
    option = option if isinstance(option, dict) else {}
    models = option.get("monetizationModels")
    names = {"SVOD": "подписка", "EST": "покупка", "TVOD": "аренда"}
    access = [name for key, name in names.items() if isinstance(models, list) and key in models]
    # Будущую дату не выдаём за релиз: предложение может быть предзаказом.
    if date and date > day:
        return f"Цифровая премьера запланирована на {date}.", False
    if option.get("purchasabilityStatus") == "PURCHASABLE" and access:
        return "ПоискКино: найден вариант просмотра на Кинопоиске — " + ", ".join(access) + ".", True
    if date:
        return (f"По данным ПоискКино, дата цифровой премьеры — {date}. "
                "Доступность в России не подтверждена."), True
    return "Пока нет подтверждения цифрового выхода.", False


class Digital:
    """Один сервис для быстрой проверки при добавлении и для утренних проверок."""

    def __init__(self, client, db):
        """До подключения планировщика работаем без фоновых запросов, например в демо."""
        self.client, self.db = client, db
        self.store = DigitalStore(db.connection)
        self.timer = None
        self.next_poll = 0

    def bind(self, timer):
        """Часы, список разрешённых пользователей и отправитель общие с новинками."""
        self.timer = timer

    def log(self, text, error=None, uid=None):
        """В журнале сохраняем код сбоя без ключей API и текста личных сообщений."""
        self.db.log_event(EventType("цифровой выход", text), action=ACTION,
                          source_error=error, vk_id=uid)

    def fetch(self, ids, day, option=False):
        """Один пакет запросов. None означает сбой, пустой словарь — пустую выборку."""
        if not self.store.reserve(day, option):
            if not option:
                self.log("Дневной лимит или запрет API: проверка отложена")
            return None
        try:
            rows = self.client.viewing_options(ids) if option else self.client.digital_dates(ids)
        except MovieApiError as exc:
            cause = exc.__cause__ or exc
            status = getattr(getattr(cause, "response", None), "status_code", None)
            if status in (401, 403, 429):
                self.store.block(day, option and status == 403)
            self.log("Сбой view-option" if option else "Сбой проверки дат",
                     f"HTTP_{status}" if status else type(cause).__name__)
            return None
        key = "movieId" if option else "id"
        return {r[key]: r for r in rows if isinstance(r, dict)
                and type(r.get(key)) is int and r[key] in ids}

    def refresh(self, ids, now):
        """Обновляет до 20 фильмов. Общий кэш отделён от истории отправок."""
        day, stamp = now.date().isoformat(), int(now.timestamp())
        dates = self.fetch(ids, day)
        options = self.fetch(ids, day, True) if dates is not None else None
        for mid in ids:
            premiere = (dates or {}).get(mid, {}).get("premiere")
            raw = premiere.get("digital") if isinstance(premiere, dict) else None
            option = (options or {}).get(mid, {}).get("viewOption")
            text, ready = describe(day, raw, option)
            # При потере карточки не считаем, что отложенная премьера уже состоялась.
            if mid not in (dates or {}):
                text, ready = "Не удалось получить карточку. Проверю позже.", False
            retry = stamp + 900 if not ready and (options is None or mid not in (dates or {})) else 0
            if ready:
                text += self.store.link(mid)
            self.store.save(mid, stamp, retry, text, ready)
        if dates is not None:
            self.log(f"Получено карточек: {len(dates)} из {len(ids)}")

    def start(self, uid, mid):
        """При первом сохранении проверяем доступность сразу. Возвращаем текст и действие после VK."""
        row = self.store.subscribe(uid, mid)
        if row["state"] != "waiting":
            return self.status(uid, mid), None
        if not self.timer or not self.timer.active(uid):
            return "Автоуведомления не активны. Напиши «расписание».", None
        now = self.timer.clock()
        cached = self.store.cached(mid)
        if not cached or not self.fresh(cached, now):
            if self.store.exhausted(now.date().isoformat()):
                return "Проверка отложена до следующего дня. Наблюдение включено.", None
            self.refresh([mid], now)
            cached = self.store.cached(mid)
        if cached["ready"] and self.store.claim(row["token"]):
            return cached["info"], partial(self.store.confirm, row["token"])
        return cached["info"] + " Наблюдение включено.", None

    def status(self, uid, mid):
        """Состояние на карточке. После неопределённой отправки показываем результат вручную."""
        row = self.store.watch(uid, mid)
        if not row:
            return "Наблюдение выключено."
        if row["state"] == "waiting":
            return ("Наблюдение включено." if self.timer and self.timer.active(uid)
                    else "Автоуведомления не активны. Напиши «расписание».")
        if row["state"] == "sent":
            return "Уведомление о цифровом выходе уже отправлено."
        cached = self.store.cached(mid)
        return "VK не подтвердил отправку. " + (cached["info"] if cached else "")

    @staticmethod
    def fresh(row, now):
        """Вчерашняя дата не запускает рассылку. Сетевой сбой повторяем через 15 минут."""
        if row["checked"] is None:
            return False
        if row["next_try"]:
            return now.timestamp() < row["next_try"]
        return datetime.fromtimestamp(row["checked"], LOCAL).date() == now.date()

    def tick(self, now):
        """Один шаг: обновить пакет или отправить одно сообщение. Между шагами доступен «стоп»."""
        if now.timestamp() < self.next_poll:
            return
        exhausted = self.store.exhausted(now.date().isoformat())
        ids = {}
        for row in self.store.pending():
            uid = row["vk_id"]
            if not self.timer.active(uid):
                continue
            if not self.fresh(row, now):
                if exhausted:
                    continue
                ids[row["kinopoisk_id"]] = None
                if len(ids) == 20:
                    break
            elif row["ready"]:
                self.notify(row)
                return
        if ids:
            self.refresh(list(ids), now)
        else:
            self.next_poll = now.timestamp() + 30

    def notify(self, row):
        """Ключ подписки стабилен даже после перезапуска, но меняется при новом согласии."""
        uid, token, mid = row["vk_id"], row["token"], row["kinopoisk_id"]
        if not self.timer.active(uid) or not self.store.claim(token):
            return
        text = f"Из твоих закладок: {row['title'][:200]}\n{row['info']}\nID: {mid}"
        reply = Reply(text, after_send=partial(self.store.confirm, token),
                      buttons=(("Открыть карточку", "movies.open", mid),))
        try:
            execute(self.timer.router, self.db, self.timer.send, user_id=uid,
                    action=ACTION, run_key=token, scheduled_reply=reply,
                    allowed_user_id=self.timer.allowed)
        except Exception as exc:
            if getattr(exc, "code", None) in (900, 901, 902):
                self.timer.set_stop(uid, True)
            self.log("Проверь доставку вручную", type(exc).__name__, uid)
