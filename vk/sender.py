"""Передаёт текст и, если возможно, фотографию. Ключ VK не уходит на сервер постеров."""
import logging
from urllib.parse import urlsplit

import requests
from vk_api import VkApi
from vk.keyboards import keyboard

logger = logging.getLogger(__name__)
POSTER_HOSTS = {"avatars.mds.yandex.net", "st.kp.yandex.net", "image.tmdb.org",
                "kinopoiskapiunofficial.tech",
                # Проверенный адрес постеров Кинопоиска из рабочей версии.
                "cdnrrviubnyuntopbez5.svc.cdn.yandex.net"}


def download(url):
    """Только доверенные HTTPS-адреса без переадресации. До 5 МиБ в памяти."""
    target = urlsplit(url)
    if (target.scheme != "https" or target.hostname not in POSTER_HOSTS
            or target.port not in (443, None) or target.username is not None):
        raise ValueError("Неизвестный адрес постера")
    with requests.get(url, stream=True, timeout=(3, 5), allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError("Нет изображения")
        data = bytearray()
        for block in response.iter_content(64 * 1024):
            data.extend(block)
            if len(data) > 5 * 1024 * 1024:
                raise ValueError("Слишком большой постер")
    if data.startswith(bytes.fromhex("ffd8ff")):
        return ("poster.jpg", bytes(data), "image/jpeg")
    if data.startswith(bytes.fromhex("89504e470d0a1a0a")):
        return ("poster.png", bytes(data), "image/png")
    raise ValueError("Неизвестный формат")


class VkSender:
    """Преобразует текст, постер и кнопки в один запрос messages.send."""
    def __init__(self, api: VkApi):
        """Принимает готовый клиент VK от шлюза."""
        self._api = api

    def _attachment(self, peer_id, url):
        """Внешняя картинка сначала превращается во вложение с идентификатором VK."""
        photo = download(url)
        address = self._api.method("photos.getMessagesUploadServer", {"peer_id": peer_id})
        response = requests.post(address["upload_url"], files={"photo": photo}, timeout=(4, 10))
        response.raise_for_status()
        result = response.json()
        saved = self._api.method("photos.saveMessagesPhoto",
                                 {key: result[key] for key in ("photo", "hash", "server")})[0]
        return f"photo{saved['owner_id']}_{saved['id']}"

    def send(self, peer_id: int, text: str, random_id: int, *, poster: str = "", buttons=()) -> int:
        """При отказе загрузки сохраняем текст. Саму отправку дважды не вызываем."""
        params = {"peer_id": peer_id, "message": text, "random_id": random_id}
        if buttons:
            params["keyboard"] = keyboard(buttons)
        if poster:
            try:
                params["attachment"] = self._attachment(peer_id, poster)
            except Exception as exc:
                logger.warning("Карточка без постера: %s", type(exc).__name__)
        return self._api.method("messages.send", params)
