"""Старт программы. Здесь соединяются настройки, база, модуль фильмов и VK. Начни чтение с
main(): здесь можно увидеть устройство бота ещё до первой команды. Для проверки без ключей
запусти python main.py --demo.
"""

import argparse
import logging
import sqlite3
from contextlib import closing

import requests
from vk_api.exceptions import VkApiError

from bootstrap import build_router
from config import load_app_settings
from core.database import Database
from vk.gateway import run_bot


def main() -> int:
    """Возвращает код завершения для терминала: 0 — штатный выход, 1 — ошибка запуска или
    работы. В обычном режиме проводит большую часть времени внутри run_bot(), пока ты не
    остановишь бот.
    """
    # argparse читает слова после имени файла. store_true делает --demo переключателем: он
    # равен True, только если ты его указал.
    parser = argparse.ArgumentParser(description="VK-бот с командами подключённых модулей")
    parser.add_argument("--demo", action="store_true", help="две команды без интернета, в памяти")
    if parser.parse_args().demo:
        logging.basicConfig(level=logging.ERROR)
        # Импорт внутри ветки нужен только для демонстрации. Ранний return ниже завершит
        # main() до чтения .env и открытия рабочей базы.
        from demo_movies import run_demo
        run_demo()
        return 0

    # В консоли время местное. Постоянный журнал event_log хранит время UTC независимо от ПК.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s",
                        datefmt="%H:%M:%S")
    try:
        settings = load_app_settings()
        if settings.debug:
            # Меняется уровень сообщений у функциональных модулей; это не создаёт новые
            # записи там, где код ничего не пишет.
            logging.getLogger("modules").setLevel(logging.DEBUG)
        # closing гарантирует вызов db.close() при выходе, в том числе из-за ошибки. Сам
        # файл SQLite при закрытии сохраняется.
        with closing(Database(settings.db_path)) as db:
            # Список модулей читаем в bootstrap.py. main запускает приложение один раз,
            # а шлюз использует один и тот же маршрутизатор для многих сообщений.
            router = build_router(db)
            run_bot(settings, router, db)
    # Ctrl+C попадает сюда, если программа ждала событие. Ошибки настроек, подключения и
    # SQLite обрабатываются отдельно.
    except KeyboardInterrupt:
        logging.info("Бот остановлен.")
    except ValueError as error:
        logging.error("%s", error)
        return 1
    except (VkApiError, requests.RequestException) as error:
        logging.error("Не удалось подключиться к VK (%s). Проверь интернет, ключ группы, VK_GROUP_ID и Long Poll.",
                      # Если у исключения есть code, выводим номер; иначе — имя его класса.
                      # Токен и содержимое запроса в этот лог не нужны.
                      getattr(error, "code", type(error).__name__))
        return 1
    except sqlite3.Error as error:
        logging.error("Ошибка SQLite: %s", error)
        return 1
    return 0


# Когда файл запустили напрямую, __name__ равно '__main__'. При импорте эта ветка не
# выполняется; SystemExit передаёт код терминалу.
if __name__ == "__main__":
    raise SystemExit(main())
