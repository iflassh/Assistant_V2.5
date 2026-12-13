"""Справочник журнала: какие события бот умеет записывать и к какой категории они относятся.

Категория отвечает на вопрос «о чём запись?», событие — «что именно произошло?».
Чтобы добавить событие, объяви его здесь, затем вызови db.log_event() там, где оно происходит.
"""
import logging
from dataclasses import dataclass


# Эти строки сохраняются в SQLite. У новой категории может быть любое понятное имя.
COMMAND = "команда"
DELIVERY = "отправка"


@dataclass(frozen=True)
class EventType:
    """Описание события, общее для всех пользователей. Фактическое время и автора пишет база."""
    category: str
    name: str
    # Уровень управляет выводом в консоль. В таблицу попадают и обычные события, и ошибки.
    level: int = logging.INFO


COMMAND_RECEIVED = EventType(COMMAND, "Команда принята")
PREPARE_FAILED = EventType(COMMAND, "Сбой подготовки ответа", logging.ERROR)
HISTORY_FAILED = EventType(COMMAND, "Сбой записи истории после отправки", logging.ERROR)
REPLY_CONFIRMED = EventType(DELIVERY, "VK подтвердил отправку")
REPLY_UNCONFIRMED = EventType(DELIVERY, "Нет подтверждения от VK", logging.WARNING)

RUN_STARTED = EventType("задача", "Внутренний запуск принят")
