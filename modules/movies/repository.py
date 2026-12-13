"""Repository (репозиторий) скрывает SQL за понятными Python-методами. Engine просит
get_shown_ids(vk_id), не зная схемы таблиц; модуль записывает показы через write_shown_ids() только
после отправки. Каталог общий, история и предпочтения привязаны к человеку.
"""

import json
import sqlite3
from typing import List, Optional, Set

from modules.movies.models import Movie


class MovieRepository:
    """Слой хранения модуля фильмов. Объекты Movie превращаются в строки SQLite и обратно
    здесь; оценки сортирует стратегия, сообщения отправляет VK-шлюз.
    """

    def __init__(self, conn: sqlite3.Connection):
        """Получает существующее соединение Database и создаёт недостающие таблицы. Соединение
        закрывает владелец, а не репозиторий.
        """
        # Переиспользуем подключение ядра — одно на всё приложение.
        self._conn = conn
        self._init_schema()

    def _init_schema(self) -> None:
        """Готовит каталог, историю, закладки, реакции и снимок премьер. Обработанные команды всех модулей хранит ядро.
        """
        # Как читать SQL ниже: INTEGER/TEXT/REAL — типы колонок; NOT NULL запрещает
        # отсутствующее значение; DEFAULT — значение по умолчанию. REFERENCES указывает
        # связь с другой таблицей. Это соединение явно не включает проверку внешних ключей
        # командой PRAGMA foreign_keys=ON. Ссылку на фильм в истории поэтому создаём после
        # того, как сам фильм сохранён в каталоге.
        self._conn.executescript(
            # PRIMARY KEY (vk_id, genre) запрещает повтор одной пары, но разрешает одному
            # человеку несколько жанров. В истории действует тот же принцип для пары
            # «человек + фильм».
            """
            CREATE TABLE IF NOT EXISTS movie_user_genres (
                vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                genre TEXT NOT NULL,
                PRIMARY KEY (vk_id, genre)
            );

            CREATE TABLE IF NOT EXISTS movies (
                kinopoisk_id INTEGER PRIMARY KEY,
                title TEXT NOT NULL,
                type TEXT DEFAULT 'unknown',
                rating REAL DEFAULT 0.0,
                votes INTEGER DEFAULT 0,
                genres TEXT DEFAULT '[]',
                description TEXT DEFAULT '',
                poster_url TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS user_shown_movies (
                vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                kinopoisk_id INTEGER NOT NULL REFERENCES movies(kinopoisk_id),
                shown_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (vk_id, kinopoisk_id)
            );

            CREATE TABLE IF NOT EXISTS user_waiting_list (
                vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                kinopoisk_id INTEGER NOT NULL REFERENCES movies(kinopoisk_id),
                added_at TEXT DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (vk_id, kinopoisk_id)
            );
            """
        )

        # Добавляем поля без пересоздания каталога V1.6. Старые записи получат NULL.
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(movies)")}
        with self._conn:
            # V2.2: добавляем только отсутствующие столбцы. Старые строки получают NULL.
            # Имена и типы заданы нами, а не получены от пользователя или из API.
            for field, kind in (("rating_imdb", "REAL"), ("votes_imdb", "INTEGER"),
                                ("rating_tmdb", "REAL"), ("votes_tmdb", "INTEGER"),
                                ("duration_minutes", "INTEGER")):
                if field not in columns:
                    self._conn.execute(f"ALTER TABLE movies ADD COLUMN {field} {kind}")
            if "year" not in columns:
                self._conn.execute("ALTER TABLE movies ADD COLUMN year INTEGER")
            if "premiere_ru" not in columns:
                self._conn.execute("ALTER TABLE movies ADD COLUMN premiere_ru TEXT")
        self._conn.executescript("""
            -- Наблюдение существует только по согласию. При удалении закладки оно прекращается.
            CREATE TABLE IF NOT EXISTS movie_digital_watch(
                vk_id INTEGER, kinopoisk_id INTEGER, token TEXT UNIQUE,
                started_at TEXT DEFAULT CURRENT_TIMESTAMP, state TEXT DEFAULT 'waiting',
                confirmed_at TEXT, PRIMARY KEY(vk_id, kinopoisk_id));
            CREATE TRIGGER IF NOT EXISTS movie_cancel_watch AFTER DELETE ON user_waiting_list
            BEGIN
                DELETE FROM movie_digital_watch
                WHERE vk_id=OLD.vk_id AND kinopoisk_id=OLD.kinopoisk_id;
            END;
            -- Общий результат проверки, а не персональная копия для каждого подписчика.
            CREATE TABLE IF NOT EXISTS movie_digital_cache(
                mid INTEGER PRIMARY KEY, checked INTEGER, next_try INTEGER, info TEXT, ready INTEGER);
            CREATE TABLE IF NOT EXISTS movie_digital_budget(
                day TEXT PRIMARY KEY, used INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0);
            CREATE TABLE IF NOT EXISTS movie_user_feedback(
                vk_id INTEGER NOT NULL, kinopoisk_id INTEGER NOT NULL,
                cinema_interest INTEGER NOT NULL CHECK(cinema_interest IN (0,1)),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(vk_id, kinopoisk_id));
            -- 0 означает «не интересно», 1–10 — личная оценка. Нет строки — нет решения.
            CREATE TABLE IF NOT EXISTS movie_reviews(
                vk_id INTEGER NOT NULL REFERENCES users(vk_id),
                kinopoisk_id INTEGER NOT NULL REFERENCES movies(kinopoisk_id),
                score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 10),
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(vk_id, kinopoisk_id));
            CREATE TABLE IF NOT EXISTS movie_last_list(
                vk_id INTEGER, position INTEGER, movie_id INTEGER, PRIMARY KEY(vk_id, position));
            CREATE TABLE IF NOT EXISTS movie_releases(
                movie_id INTEGER PRIMARY KEY, release_date TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS movie_refresh(
                feed TEXT PRIMARY KEY, updated_at INTEGER NOT NULL);
        """)

    def review(self, uid, mid):
        """Отличаем явное «не интересно» (0) от отсутствия оценки (None)."""
        row = self._conn.execute(
            "SELECT score FROM movie_reviews WHERE vk_id=? AND kinopoisk_id=?", (uid, mid)
        ).fetchone()
        return row[0] if row else None

    def write_review(self, uid, mid, score):
        """Одна актуальная оценка. При исправлении не накапливаем старые голоса."""
        with self._conn:
            if score is None:
                self._conn.execute("DELETE FROM movie_reviews WHERE vk_id=? AND kinopoisk_id=?",
                                   (uid, mid))
                return
            if type(score) is not int or not 0 <= score <= 10:
                raise ValueError("Ожидается отметка 0 или целая оценка от 1 до 10")
            self._conn.execute("""
                INSERT INTO movie_reviews(vk_id, kinopoisk_id, score) VALUES (?,?,?)
                ON CONFLICT(vk_id, kinopoisk_id) DO UPDATE SET
                    score=excluded.score, updated_at=CURRENT_TIMESTAMP
                WHERE score != excluded.score""", (uid, mid, score))

    def reviews(self, uid):
        """Последнее изменение вверху. rowid разрешает совпадение времени."""
        return self._conn.execute("""
            SELECT r.kinopoisk_id, m.title, r.score FROM movie_reviews r
            JOIN movies m USING(kinopoisk_id) WHERE r.vk_id=?
            ORDER BY r.updated_at DESC, r.rowid DESC""", (uid,)).fetchall()

    def signals(self, uid):
        """Читаем по одной строке на фильм, даже если у него три разных отметки."""
        rows = self._conn.execute("""
            WITH selected AS (
                SELECT kinopoisk_id FROM movie_reviews WHERE vk_id=:uid
                UNION SELECT kinopoisk_id FROM user_waiting_list WHERE vk_id=:uid
                UNION SELECT kinopoisk_id FROM movie_user_feedback WHERE vk_id=:uid AND cinema_interest=1
            )
            SELECT s.kinopoisk_id, m.genres, r.score, f.cinema_interest
            FROM selected s JOIN movies m USING(kinopoisk_id)
            LEFT JOIN movie_reviews r ON r.kinopoisk_id=s.kinopoisk_id AND r.vk_id=:uid
            LEFT JOIN movie_user_feedback f ON f.kinopoisk_id=s.kinopoisk_id AND f.vk_id=:uid
        """, {"uid": uid})
        return [(mid, json.loads(genres or "[]"), score, cinema)
                for mid, genres, score, cinema in rows]

    def feedback_state(self, uid, mid):
        """Отдельно проверяем закладку и желание сходить в кино. Это разные намерения."""
        row = self._conn.execute("""
            SELECT EXISTS(SELECT 1 FROM user_waiting_list WHERE vk_id=? AND kinopoisk_id=?),
                   EXISTS(SELECT 1 FROM movie_user_feedback WHERE vk_id=? AND kinopoisk_id=?
                          AND cinema_interest=1)""", (uid, mid, uid, mid)).fetchone()
        return bool(row[0]), bool(row[1])

    def set_interest(self, uid, mid, enabled):
        """Одна запись на человека и фильм. Повторный клик не увеличивает вес интереса."""
        with self._conn:
            self._conn.execute("""
                INSERT INTO movie_user_feedback(vk_id, kinopoisk_id, cinema_interest)
                VALUES (?,?,?) ON CONFLICT(vk_id,kinopoisk_id) DO UPDATE SET
                cinema_interest=excluded.cinema_interest, updated_at=CURRENT_TIMESTAMP
                WHERE cinema_interest != excluded.cinema_interest""", (uid, mid, int(enabled)))

    def write_last_list(self, user_id, ids):
        """Только внутри транзакции подтверждения: запоминаем порядок, который видел человек."""
        self._conn.execute("DELETE FROM movie_last_list WHERE vk_id=?", (user_id,))
        self._conn.executemany("INSERT INTO movie_last_list VALUES (?,?,?)",
                               [(user_id, i, mid) for i, mid in enumerate(ids, 1)])

    def by_position(self, user_id, position):
        """Номер 2 относится к последнему подтверждённому списку конкретного человека."""
        row = self._conn.execute("""SELECT m.* FROM movies m JOIN movie_last_list l
            ON m.kinopoisk_id=l.movie_id WHERE l.vk_id=? AND l.position=?""",
            (user_id, position)).fetchone()
        return self.row_to_movie(row) if row else None

    def refreshed_at(self):
        """Возвращает время последнего полного обновления ленты или None до первой загрузки."""
        row = self._conn.execute("SELECT updated_at FROM movie_refresh WHERE feed='ru'").fetchone()
        return row[0] if row else None

    def replace_releases(self, movies, stamp):
        """Меняем только состав ленты. История, закладки и старый каталог остаются."""
        with self._conn:
            self._conn.execute("DELETE FROM movie_releases")
            for movie in movies:
                self._upsert_movie(movie)
                self._conn.execute("INSERT INTO movie_releases VALUES (?,?)",
                                   (movie.kinopoisk_id, movie.premiere_ru))
            self._conn.execute("INSERT OR REPLACE INTO movie_refresh VALUES ('ru',?)", (stamp,))

    def releases(self, first, last):
        """Читает премьеры в заданном интервале, исключая записи с изменившейся датой."""
        rows = self._conn.execute("""SELECT m.* FROM movies m JOIN movie_releases r
            ON r.movie_id=m.kinopoisk_id WHERE r.release_date BETWEEN ? AND ?
            AND m.premiere_ru=r.release_date""", (first, last))
        return [self.row_to_movie(row) for row in rows]

    def get_catalog(self) -> List[Movie]:
        """Возвращает весь локальный каталог в виде списка Movie, сначала по рейтингу, затем по
        голосам. Лимита 50 здесь нет: важный кандидат может находиться дальше первых 50
        строк.
        """
        # ORDER BY ... DESC означает «по убыванию». SQL готовит каталог целиком; личный
        # лимит и исключение уже показанных остаются у Engine.
        rows = self._conn.execute(
            "SELECT * FROM movies ORDER BY rating DESC, votes DESC"
        ).fetchall()

        # fetchall() даёт строки, а этой короткой записью мы вызываем row_to_movie для
        # каждой строки. При пустой таблице результат — [].
        return [self.row_to_movie(r) for r in rows]

    # ------------------------------------------------------------------
    # Предпочтения пользователя (жанры)
    # ------------------------------------------------------------------

    def get_user_genres(self, vk_id: int) -> List[str]:
        """Читает все жанры конкретного пользователя в алфавитном порядке. Если предпочтений
        нет, возвращает пустой список, который допустим для обеих стратегий.
        """
        rows = self._conn.execute(
            "SELECT genre FROM movie_user_genres WHERE vk_id = ? ORDER BY genre",
            (vk_id,),
        ).fetchall()
        # r['genre'] берёт значение одной колонки. Список будет содержать строки, а не
        # объекты sqlite3.Row.
        return [r["genre"] for r in rows]

    def set_user_genres(self, vk_id: int, genres: List[str]) -> None:
        """Заменяет весь набор жанров одного пользователя за одну транзакцию. Перед вызовом
        нужен пользователь в users. Команда «фильм» эти настройки читает, но не изменяет.
        """
        # Сначала удаляем старый список этого человека, потом вставляем новый. Если в одной
        # вставке ошибка, прежние жанры не должны исчезнуть наполовину.
        with self._conn:  # транзакция: delete+insert атомарны
            self._conn.execute(
                "DELETE FROM movie_user_genres WHERE vk_id = ?", (vk_id,)
            )
            # executemany выполняет один шаблон SQL для последовательности наборов
            # значений. Пустой список после DELETE означает «очистить предпочтения».
            self._conn.executemany(
                "INSERT INTO movie_user_genres (vk_id, genre) VALUES (?, ?)",
                [(vk_id, g) for g in genres],
            )

    # ------------------------------------------------------------------
    # Кэш фильмов
    # ------------------------------------------------------------------

    def update_metrics(self, movies):
        """Обновляет только оценки, голоса и длительность уже сохранённых фильмов."""
        from dataclasses import replace
        updated = 0
        with self._conn:
            for fresh in movies:
                old = self.get_movie(fresh.kinopoisk_id)
                if old:
                    # replace создаёт копию старой карточки с выбранными новыми полями.
                    self._upsert_movie(replace(
                        old, rating=fresh.rating, votes=fresh.votes,
                        rating_imdb=fresh.rating_imdb, votes_imdb=fresh.votes_imdb,
                        rating_tmdb=fresh.rating_tmdb, votes_tmdb=fresh.votes_tmdb,
                        duration_minutes=fresh.duration_minutes))
                    updated += 1
        return updated

    def _upsert_movie(self, movie: Movie) -> None:
        """Записывает одну полную карточку по kinopoisk_id, в том числе обновлённые поля
        фильма. Транзакцией управляет вызывающий метод, чтобы целая пачка сохранилась
        вместе.
        """
        # Обновляем строку на месте: связи с историей и закладками сохраняются.
        self._conn.execute(
            """
            INSERT INTO movies
                (kinopoisk_id, title, type, rating, votes,
                 genres, description, poster_url, year, premiere_ru,
                 rating_imdb, votes_imdb, rating_tmdb, votes_tmdb, duration_minutes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(kinopoisk_id) DO UPDATE SET
                title=excluded.title, type=excluded.type,
                -- COALESCE берёт первое известное значение. Не стираем данные при пропусках.
                rating=COALESCE(NULLIF(excluded.rating, 0), movies.rating),
                rating_imdb=COALESCE(excluded.rating_imdb, movies.rating_imdb),
                votes_imdb=COALESCE(excluded.votes_imdb, movies.votes_imdb),
                rating_tmdb=COALESCE(excluded.rating_tmdb, movies.rating_tmdb),
                votes_tmdb=COALESCE(excluded.votes_tmdb, movies.votes_tmdb),
                duration_minutes=COALESCE(excluded.duration_minutes, movies.duration_minutes),
                year=COALESCE(excluded.year, movies.year),
                premiere_ru=COALESCE(excluded.premiere_ru, movies.premiere_ru),
                votes=COALESCE(NULLIF(excluded.votes, 0), movies.votes), genres=excluded.genres,
                description=COALESCE(NULLIF(excluded.description, ''), movies.description),
                poster_url=COALESCE(NULLIF(excluded.poster_url, ''), movies.poster_url)
            """,
            (
                movie.kinopoisk_id,
                movie.title,
                movie.type,
                movie.rating,
                movie.votes,
                # ensure_ascii=False — чтобы «фантастика» хранилась читаемо
                json.dumps(movie.genres, ensure_ascii=False),
                movie.description,
                movie.poster_url, movie.year, movie.premiere_ru,
                movie.rating_imdb, movie.votes_imdb, movie.rating_tmdb, movie.votes_tmdb,
                movie.duration_minutes,
            ),
        )

    def save_movie(self, movie: Movie) -> None:
        """Сохраняет одну карточку в собственной транзакции. Обёртка нужна, например,
        демонстрации с одним фильмом.
        """
        # Тот же _upsert_movie применяют и save_movies, и список «посмотрю позже»: способ
        # сериализации фильма определён в одном месте.
        with self._conn:
            self._upsert_movie(movie)

    def save_movies(self, movies: List[Movie]) -> None:
        """Сохраняет полученную пачку за одну транзакцию. Добавление фильма в общий каталог не
        означает, что кто-либо получил его в VK.
        """
        with self._conn:
            for movie in movies:
                self._upsert_movie(movie)

    @staticmethod
    def row_to_movie(row) -> Movie:
        """Собирает Movie из строки SQLite, обращаясь к колонкам по имени. Обратная операция к
        _upsert_movie: особенно заметна на списке жанров.
        """
        return Movie(
            kinopoisk_id=row["kinopoisk_id"],
            title=row["title"],
            type=row["type"],
            rating_imdb=row["rating_imdb"], votes_imdb=row["votes_imdb"],
            rating_tmdb=row["rating_tmdb"], votes_tmdb=row["votes_tmdb"],
            duration_minutes=row["duration_minutes"],
            rating=row["rating"],
            votes=row["votes"],
            # SQLite хранит genres как текст JSON. json.loads возвращает Python-список; при
            # записи json.dumps делал обратное.
            genres=json.loads(row["genres"]),
            description=row["description"],
            poster_url=row["poster_url"], year=row["year"], premiere_ru=row["premiere_ru"],
        )

    def get_movie(self, kinopoisk_id: int) -> Optional[Movie]:
        """Ищет один фильм по ID. При совпадении возвращает объект Movie; если записи нет —
        None, а не пустой фильм.
        """
        row = self._conn.execute(
            "SELECT * FROM movies WHERE kinopoisk_id = ?", (kinopoisk_id,)
        ).fetchone()
        # Выражение A if условие else B выбирает значение. Нельзя передать None в
        # row_to_movie: там ожидаются именованные колонки.
        return self.row_to_movie(row) if row is not None else None

    # ------------------------------------------------------------------
    # История показов
    # ------------------------------------------------------------------

    def get_shown_ids(self, vk_id: int) -> Set[int]:
        """Возвращает множество ID фильмов, уже отправленных этому человеку. «Показан» здесь
        значит «VK подтвердил отправку», а не «человек посмотрел фильм».
        """
        rows = self._conn.execute(
            "SELECT kinopoisk_id FROM user_shown_movies WHERE vk_id = ?",
            (vk_id,),
        ).fetchall()
        # Фигурные скобки в этом выражении создают set, а не словарь. Для каждого кандидата
        # Engine быстро проверяет «есть ли его ID среди отправленных?».
        return {r["kinopoisk_id"] for r in rows}

    def mark_movies_shown(self, vk_id: int, kinopoisk_ids: List[int]) -> None:
        """Отдельная запись, например для самопроверки без отправки в VK."""
        with self._conn:
            self.write_shown_ids(vk_id, kinopoisk_ids)

    def write_shown_ids(self, vk_id: int, kinopoisk_ids: List[int]) -> None:
        """Записывает пары человек/фильм внутри транзакции вызывающего.

        Здесь намеренно нет with или commit. В рабочем боте транзакцией владеет
        Database.confirm_reply: при сбое откатятся и показы, и отметка команды.
        """
        self._conn.executemany(
            "INSERT OR IGNORE INTO user_shown_movies (vk_id, kinopoisk_id) VALUES (?, ?)",
            [(vk_id, movie_id) for movie_id in kinopoisk_ids],
        )

    # ------------------------------------------------------------------
    # Список ожидания
    # ------------------------------------------------------------------

    def add_to_waiting_list(self, vk_id: int, movie: Movie) -> None:
        """Кладёт фильм в каталог и сохраняет ссылку на него в личном списке «посмотрю позже».
        Команда «закладки» читает этот список только для автора сообщения.
        """
        # В одной транзакции создаём/обновляем карточку, затем сохраняем пару ID, чтобы
        # заголовок и рейтинг не дублировались в личном списке.
        with self._conn:
            self._upsert_movie(movie)
            self._conn.execute(
                "INSERT OR IGNORE INTO user_waiting_list (vk_id, kinopoisk_id) VALUES (?, ?)",
                (vk_id, movie.kinopoisk_id),
            )

    def get_waiting_list(self, vk_id: int) -> List[Movie]:
        """Возвращает отложенные фильмы по времени добавления. Для получения названий и оценок
        объединяет личные ссылки с общим каталогом.
        """
        # w и m в запросе — короткие имена таблиц. JOIN находит карточку по совпадению
        # kinopoisk_id, WHERE оставляет список выбранного человека.
        rows = self._conn.execute(
            """
            SELECT m.*
            FROM user_waiting_list w
            JOIN movies m ON m.kinopoisk_id = w.kinopoisk_id
            WHERE w.vk_id = ?
            ORDER BY w.added_at DESC, w.rowid DESC
            """,
            (vk_id,),
        ).fetchall()
        return [self.row_to_movie(r) for r in rows]

    def remove_from_waiting_list(self, vk_id: int, kinopoisk_id: int) -> None:
        """Убирает из личного списка только связь пользователя с этим фильмом. Сам фильм в
        каталоге и записи истории показов не удаляются.
        """
        with self._conn:
            # В DELETE нужны оба ID, иначе можно затронуть чужой список или все записи
            # одного пользователя.
            self._conn.execute(
                "DELETE FROM user_waiting_list WHERE vk_id = ? AND kinopoisk_id = ?",
                (vk_id, kinopoisk_id),
            )


# --- Самопроверка репозитория ---
if __name__ == "__main__":
    import os
    from core.database import Database

    # Ручная самопроверка пересоздаёт test_movie_repo.sqlite в текущей папке и затем
    # удаляет его. Это специальный тестовый файл, не рабочая база бота.
    TEST_DB = "test_movie_repo.sqlite"
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)

    # Порядок важен: сначала ядро (users), потом репозиторий
    db = Database(TEST_DB)
    repo = MovieRepository(db.connection)

    db.ensure_user(1)
    repo.set_user_genres(1, ["фантастика", "драма"])
    print("Жанры:", repo.get_user_genres(1))

    movie = Movie(kinopoisk_id=100, title="Интерстеллар",
                  rating=8.6, votes=500000, genres=["фантастика", "драма"])
    repo.add_to_waiting_list(1, movie)
    print("Ожидание:", [m.title for m in repo.get_waiting_list(1)])

    repo.mark_movies_shown(1, [100])
    print("Показано:", repo.get_shown_ids(1))

    db.close()
    os.remove(TEST_DB)
    print("✓ Проверки MovieRepository прошли")
