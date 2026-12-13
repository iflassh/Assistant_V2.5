"""Преобразование кнопок проекта в клавиатуру VK и разбор ответа пользователя."""
import json
from vk_api.keyboard import VkKeyboard


def keyboard(buttons):
    """Каждая кнопка хранит действие и номер объекта, а не позицию в списке."""
    layout = VkKeyboard(inline=True)
    for index, (label, action, key) in enumerate(buttons):
        # Цифры размещаем по три в ряд. Остальные действия — на отдельных строках.
        if index and (not label.isdecimal() or index % 3 == 0):
            layout.add_line()
        # Текстовая кнопка даёт обычное событие message_new со служебным полем payload.
        layout.add_button(label, payload={"v": 1, "action": action, "id": key})
    return layout.get_keyboard()


def decode(raw):
    """Возвращает только ожидаемые поля. Доверять ID автора из кнопки нельзя."""
    if isinstance(raw, str):
        if len(raw) > 512:
            return None
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return None
    if not isinstance(raw, dict) or set(raw) != {"v", "action", "id"}:
        return None
    key = raw["id"]
    if type(raw["v"]) is not int or raw["v"] != 1 or not isinstance(raw["action"], str):
        return None
    if type(key) is not int or not 0 < key < 2**63:
        return None
    return raw["action"], key
