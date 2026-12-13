"""Получает одно событие VK. Проверяет автора и личный диалог, затем обращается
к общей таблице команд. Содержимое ответа готовит выбранный модуль.
"""
from collections.abc import Callable
from core.database import Database
from core.executor import DeliveryError, execute  # DeliveryError доступен и по старому пути
from core.router import CommandRouter
from vk.keyboards import decode


# Callable[..., int] описывает send: принимает адресата, текст и ключ отправки, опционально постер и кнопки;
# возвращает номер сообщения.
def handle_event(event: dict, router: CommandRouter, db: Database,
                 send: Callable[..., int], allowed_user_id: int | None = None) -> None:
    """Принимает одно событие VK в виде словаря. Неподходящее событие пропускает; на команду
    отвечает в тот же диалог. История показов ждёт успеха, личный выбор сохраняется сразу. Ничего не
    возвращает вызывающему коду (-> None).
    """
    # Ранний return завершает обработку только этого события. Цикл в gateway.py продолжит
    # слушать следующие сообщения.
    if event.get("type") != "message_new":
        return
    payload = event.get("object")
    # get() безопасно вернёт None при отсутствии поля; isinstance проверяет форму данных
    # перед следующим обращением к словарю.
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict):
        return
    # from_id — кто написал, peer_id — куда отвечать. В личном диалоге с человеком эти
    # номера совпадают; беседу этот бот пропустит.
    user_id = message.get("from_id")
    peer_id = message.get("peer_id")
    if message.get("out") or type(user_id) is not int or user_id <= 0 or peer_id != user_id:
        return  # только входящие личные сообщения от людей
    # Ограничение позволяет проверять бота только со своего профиля. При значении None это
    # условие не ограничивает собеседников.
    if allowed_user_id is not None and user_id != allowed_user_id:
        return
    text = message.get("text")
    if not isinstance(text, str):
        return
    # При наличии payload не угадываем цель по надписи на кнопке.
    # Некорректное нажатие не должно стать другой командой.
    raw = message.get("payload")
    target = decode(raw) if raw is not None else router.parse_argument(text)
    if raw is not None and not target:
        return
    if target:
        action, key = target
        if not router.has_button(action):
            return
        command = action
    else:
        key = None
        action = router.action_for(text)
        command = text.strip().casefold()
    if action is None:
        return
    message_id = message.get("conversation_message_id") or message.get("id")
    if type(message_id) is not int or message_id <= 0:
        return
    # Дальше тот же путь, которым пользуется внутренний запуск без сообщения.
    execute(router, db, send, user_id=user_id, action=action, command=command, item_key=key,
            message_id=message_id, allowed_user_id=allowed_user_id)
