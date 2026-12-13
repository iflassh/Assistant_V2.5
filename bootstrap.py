"""Список включённых модулей. Это место меняется при подключении новой команды.

main.py запускает инфраструктуру, а build_router() один раз подключает модули.
Чтобы добавить городские новости, здесь появятся импорт и один вызов регистрации.
"""
from core.database import Database
from core.router import CommandRouter
from modules.movies.commands import register as register_movies


def build_router(db: Database) -> CommandRouter:
    """Собирает маршруты рабочего бота. У модулей свои настройки, клиенты и таблицы."""
    router = CommandRouter()
    register_movies(router, db)
    return router


def build_scheduler(settings, router, db, send):
    """Только точка сборки знает, какой модуль должен запускаться по утрам."""
    from core.scheduler import Scheduler
    return Scheduler(settings, router, db, send, "movies.new_releases")
