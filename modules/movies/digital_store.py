"""SQLite для цифровых релизов. Схему создаёт MovieRepository при старте."""
from uuid import uuid4


class DigitalStore:
    """Разделяет личное согласие, общие данные фильма и расход запросов."""

    def __init__(self, conn):
        """Берём подключение бота, не открывая второй файл базы."""
        self.conn = conn

    def watch(self, uid, mid):
        """Возвращает одну подписку или None, в том числе для старой закладки."""
        return self.conn.execute(
            "SELECT * FROM movie_digital_watch WHERE vk_id=? AND kinopoisk_id=?",
            (uid, mid)).fetchone()

    def subscribe(self, uid, mid):
        """Повторное нажатие не меняет ключ. Новая закладка получит новый ключ."""
        with self.conn:
            self.conn.execute("""INSERT OR IGNORE INTO movie_digital_watch(vk_id,kinopoisk_id,token)
                SELECT vk_id,kinopoisk_id,? FROM user_waiting_list WHERE vk_id=? AND kinopoisk_id=?""",
                (uuid4().hex, uid, mid))
        return self.watch(uid, mid)

    def stop(self, uid, mid):
        """Отключает наблюдение, но оставляет саму закладку."""
        with self.conn:
            self.conn.execute("DELETE FROM movie_digital_watch WHERE vk_id=? AND kinopoisk_id=?",
                              (uid, mid))

    def pending(self):
        """Старые проверки первыми: при ограниченной квоте очередь движется вперёд."""
        return self.conn.execute("""SELECT w.*,c.checked,c.next_try,c.info,c.ready,m.title
            FROM movie_digital_watch w JOIN movies m USING(kinopoisk_id)
            LEFT JOIN movie_digital_cache c ON c.mid=w.kinopoisk_id
            WHERE w.state='waiting' ORDER BY c.checked,w.started_at,w.vk_id""").fetchall()

    def claim(self, token):
        """Перед сетью фиксируем попытку. При обрыве нельзя узнать, дошло ли сообщение."""
        with self.conn:
            return self.conn.execute("""UPDATE movie_digital_watch SET state='uncertain'
                WHERE token=? AND state='waiting'""", (token,)).rowcount == 1

    def confirm(self, token):
        """Вызывается внутри транзакции confirm_reply или confirm_run после ответа VK."""
        self.conn.execute("""UPDATE movie_digital_watch SET state='sent',
            confirmed_at=CURRENT_TIMESTAMP WHERE token=?""", (token,))

    def cached(self, mid):
        """Результат общий для всех зрителей одного фильма."""
        return self.conn.execute("SELECT * FROM movie_digital_cache WHERE mid=?", (mid,)).fetchone()

    def save(self, mid, stamp, retry, text, ready):
        """При сбое не подменяем неизвестный результат вчерашней датой."""
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO movie_digital_cache VALUES (?,?,?,?,?)",
                              (mid, stamp, retry, text, int(ready)))

    def exhausted(self, day):
        """Не сдвигать очередь, если запросы за сегодня уже закончились."""
        return self.conn.execute("""SELECT 1 FROM movie_digital_budget
            WHERE day=? AND (used>=40 OR blocked=2)""", (day,)).fetchone() is not None

    def link(self, mid):
        """Ссылка ведёт на карточку, а не на гарантированно доступный видеоплеер."""
        movie = self.conn.execute(
            "SELECT type FROM movies WHERE kinopoisk_id=?", (mid,)).fetchone()
        kind = "series" if movie and movie["type"] == "tv-series" else "film"
        return f"\nКарточка: https://www.kinopoisk.ru/{kind}/{mid}/"

    def reserve(self, day, option):
        """До запроса списываем единицу. Перезапуск не обнуляет дневной лимит модуля."""
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO movie_digital_budget(day) VALUES(?)", (day,))
            return self.conn.execute("""UPDATE movie_digital_budget SET used=used+1
                WHERE day=? AND used<40 AND blocked<?""", (day, 1 if option else 2)).rowcount == 1

    def block(self, day, option_only):
        """При запрете view-option отключаем только этот метод, при общем лимите — оба."""
        with self.conn:
            self.conn.execute("UPDATE movie_digital_budget SET blocked=max(blocked,?) WHERE day=?",
                              (1 if option_only else 2, day))
