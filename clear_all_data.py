"""Полный сброс локальной базы Assistant без запроса подтверждения. Запускай отдельно, остановив main.py."""
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from config import get_db_path

# Сначала дочерние таблицы, потом фильмы и пользователи. Учитываем старые версии.
TABLES = """movie_reviews movie_digital_watch movie_digital_cache movie_digital_budget
movie_user_feedback movie_last_list movie_releases movie_refresh user_waiting_list
movie_user_genres user_shown_movies movie_answered_commands deliveries completed_runs
answered_commands event_log notification_settings scheduled_runs movies users""".split()


def inspect_db(conn):
    """Проверяем характерные таблицы и отказываемся работать с незнакомой базой."""
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = {"users", "movies", "user_shown_movies", "answered_commands", "event_log"}
    extra = {name for name in names if not name.startswith("sqlite_")} - set(TABLES)
    if not required <= names or extra:
        raise ValueError("Неизвестная структура базы. Проверь DB_PATH и версию проекта.")
    return names


def reset(path, ask=None):
    """Останавливаем запись на время копирования. При ошибке удаление откатится целиком."""
    path = Path(path).resolve(strict=True)
    uri = path.as_uri()
    with closing(sqlite3.connect(uri + "?mode=rw", uri=True, timeout=3)) as db:
        print(f"База: {path}")
        # Старые тесты V2.5 могут передать собственную функцию подтверждения.
        # При запуске файла из PyCharm вопроса нет: ask равен None.
        if ask is not None and ask("Подтверждение: ").strip() != "CLEAR ALL":
            return None
        db.execute("PRAGMA foreign_keys=ON")
        with db:
            db.execute("BEGIN IMMEDIATE")
            names = inspect_db(db)
            folder = path.parent / "backups"
            folder.mkdir(mode=0o700, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup = folder / f"{path.stem}_{stamp}.sqlite"
            backup.touch(mode=0o600, exist_ok=False)
            # У второго соединения нет незавершённой записи, оно видит весь снимок.
            with closing(sqlite3.connect(uri + "?mode=ro", uri=True)) as source, \
                    closing(sqlite3.connect(backup)) as target:
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Резервная копия не прошла проверку.")
            for table in TABLES:
                if table in names:
                    db.execute(f"DELETE FROM {table}")
            if "sqlite_sequence" in names:
                db.execute("DELETE FROM sqlite_sequence")
            for table in TABLES:
                if table in names and db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    raise ValueError(f"В таблице {table} остались строки. Отмена.")
        return backup


def main():
    """Используем тот же DB_PATH, что и бот. Токены для очистки не нужны."""
    try:
        backup = reset(get_db_path())
    except (OSError, sqlite3.Error, ValueError, EOFError, KeyboardInterrupt) as error:
        print(f"Сброс не завершён: {error}")
        return 1
    print(f"Данные очищены. Резервная копия: {backup}")
    print("Отказы «стоп» сброшены. Проверь MORNING_USERS перед запуском бота.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())