"""Общий сценарий для команды и запуска без входящего сообщения.
Исполнитель работает последовательно. Он не читает события VK и не выбирает фильмы.
"""
from collections.abc import Callable
from time import monotonic
from uuid import uuid4
from zlib import crc32

from core.database import Database
from core.events import (COMMAND_RECEIVED, HISTORY_FAILED, PREPARE_FAILED, RUN_STARTED,
                         REPLY_CONFIRMED, REPLY_UNCONFIRMED, EventType)
from core.router import Card, CommandRouter, Reply


class DeliveryError(Exception):
    """Нет положительного подтверждения от отправителя."""


def execute(router: CommandRouter, db: Database, send: Callable[..., int],
            *, user_id: int, action: str, message_id: int | None = None,
            run_key: str | None = None, command: str | None = None,
            allowed_user_id: int | None = None, scheduled_reply: Reply | None = None,
            item_key: int | None = None) -> bool:
    """Вернёт True после сохранения истории, False для повтора или запрета.
    Ошибки передаём вызывающему коду: там решают, продолжать ли цикл.
    run_key — стабильное имя конкретного запуска, например morning:2026-12-13.
    """
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("Ожидается положительный ID")
    if allowed_user_id is not None and user_id != allowed_user_id:
        return False

    if message_id is not None:
        if type(message_id) is not int or message_id <= 0 or run_key is not None:
            raise ValueError("Нужен только номер входящего сообщения")
        if db.already_answered(user_id, message_id):
            return False
        identity = f"{user_id}:{message_id}"  # сохраняем ключи V1.5
        trigger = "button" if item_key is not None else "vk"
    else:
        if not isinstance(run_key, str) or not run_key.strip():
            raise ValueError("Для внутренней задачи нужен run_key")
        if db.completed(user_id, action, run_key):
            return False
        identity = f"internal:{user_id}:{len(action)}:{action}:{run_key}"
        trigger = "schedule" if scheduled_reply is not None else "internal"

    # Номер попытки для поиска в журнале. Он не заменяет постоянный ключ отправки.
    run_id = uuid4().hex
    start = monotonic()
    reply = None

    def record(event_type: EventType, error: Exception | None = None) -> None:
        """Все записи одной попытки получают одну пару (автор, номер входящего сообщения)."""
        # В журнал попадают только служебные признаки, без тела ответа и ключей API.
        db.log_event(event_type, vk_id=user_id, message_id=message_id,
                     command=command, error=error, run_id=run_id,
                     action=action, trigger_kind=trigger, duration_ms=round((monotonic()-start)*1000),
                     data_source=reply.data_source if reply else None,
                     source_error=reply.source_error if reply else None)

    record(COMMAND_RECEIVED if message_id else RUN_STARTED)
    # Одинаковый вызов для любого модуля: получаем текст и, возможно, действие
    # для записи истории. Вызов prepare пока не подтверждает доставку.
    try:
        saved = db.planned(identity)
        if saved:
            # При повторе исходного события продолжаем прежний список.
            reply = Reply("", data_source="sqlite", cards=tuple(
                Card(r["item_key"], r["body"], r["poster"], db.restore_buttons(r)) for r in saved))
        else:
            # Защита от повторного события уже сработала выше, до изменения закладок.
            if item_key is not None:
                reply = router.press(action, user_id, item_key)
            elif scheduled_reply is not None:
                reply = scheduled_reply
            else:
                reply = router.resolve(action)(user_id)
            if isinstance(reply, Reply) and reply.cards:
                db.plan_cards(identity, user_id, action, reply.cards)
        if not isinstance(reply, Reply) or not (reply.cards or reply.text.strip()):
            reply = None
            raise ValueError("Обработчик не вернул ответ")
    except Exception as error:
        record(PREPARE_FAILED, error)
        raise

    # Для обычного текста оставляем тот же ключ V1.6. Для серии у каждой
    # карточки свой стабильный ключ даже при повторе другой командой.
    shown = db.delivered_keys(user_id, action) if reply.cards else set()
    for part in reply.cards or (Card(0, reply.text, reply.poster, reply.buttons),):
        if part.key in shown:
            continue
        token = f"card:{user_id}:{action}:{part.key}" if reply.cards else identity
        random_id = (crc32(token.encode()) & 0x7fffffff) or 1
        try:
            # Старые текстовые ответы не требуют дополнительных аргументов.
            extras = {}
            if part.poster:
                extras["poster"] = part.poster
            if part.buttons:
                extras["buttons"] = part.buttons
            confirmation = send(user_id, part.text, random_id, **extras)
            if type(confirmation) is not int or confirmation <= 0:
                raise DeliveryError("Нет подтверждения от VK")
        except Exception as error:
            record(REPLY_UNCONFIRMED, error)
            raise
        if reply.cards:
            record(REPLY_CONFIRMED)
            try:
                db.confirm_card(identity, part.key, confirmation)
            except Exception as error:
                record(HISTORY_FAILED, error)
                raise

    # После подтверждения сначала сохраняем рабочую историю, не задерживая её ради лога.
    try:
        if message_id is not None:
            db.confirm_reply(user_id, message_id, reply.after_send)
        else:
            db.confirm_run(user_id, action, run_key, reply.after_send)
    except Exception as error:
        # VK уже подтвердил приём; не называем ошибку SQLite неудачной отправкой.
        if not reply.cards:
            record(REPLY_CONFIRMED)
        record(HISTORY_FAILED, error)
        raise
    if not reply.cards:
        record(REPLY_CONFIRMED)
    return True
