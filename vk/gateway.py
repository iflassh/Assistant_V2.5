"""Шлюз VK — точка входа для связи с сообществом. Long Poll означает, что бот сам ждёт
события от VK. Шлюз переводит их в вызовы handle_event() и предоставляет обработчику способ
отправить ответ.
"""

import logging
import time
from queue import Queue, Empty, Full
from threading import Event, Thread

from bootstrap import build_scheduler

import requests
from vk_api import VkApi
from vk_api.bot_longpoll import VkBotLongPoll

from config import AppSettings
from core.database import Database
from core.router import CommandRouter
from vk.handler import handle_event
from vk.sender import VkSender

# getLogger(__name__) подписывает записи именем модуля; общий формат и уровень выбраны в
# main.py.
logger = logging.getLogger(__name__)


class _Session(requests.Session):
    """Сеанс HTTP на базе requests.Session. Дочерний класс переиспользует готовое сетевое
    поведение и меняет только время ожидания по умолчанию.
    """
    def request(self, method, url, **kwargs):
        """**kwargs собирает дополнительные именованные аргументы в словарь. Если вызывающий
        код не задал timeout, задаём интервалы подключения и чтения в секундах.
        """
        kwargs.setdefault("timeout", (5, 15))
        # super() вызывает исходный метод requests.Session, чтобы не переписывать отправку
        # HTTP-запроса.
        return super().request(method, url, **kwargs)


def run_bot(settings: AppSettings, router: CommandRouter, db: Database) -> None:
    """Открывает соединение с VK и передаёт события по очереди. Список модулей
    и их команды находятся за router; этот файл не меняется при их добавлении.
    """
    # with закрывает сеанс VK API при выходе. У объекта Long Poll своя HTTP-сессия — она
    # закрывается в finally ниже.
    with _Session() as session:
        api = VkApi(token=settings.vk_token, api_version="5.199", session=session)
        # Передаём ID сообщества, а не автора сообщения. Библиотека получает у VK адрес,
        # ключ и позицию для чтения событий.
        poll = VkBotLongPoll(api, settings.vk_group_id)

        send = VkSender(api).send

        scheduler = build_scheduler(settings, router, db, send)
        logger.info("Бот готов. Расписание: %s, получателей: %s.",
                    settings.morning_time, len(scheduler.users))

        def process(event):
            """Сбой одного события не должен прервать следующие."""
            try:
                handle_event(event.raw, router, db, send, settings.allowed_user_id)
            except Exception as error:
                logger.error("Ошибка события (%s); подробности этапа — в event_log.",
                             type(error).__name__)

        if not scheduler.users:
            # Прежний режим V1.7 не требует второго потока.
            try:
                while True:
                    try:
                        events = poll.check()
                    except (requests.RequestException, ValueError):
                        logger.warning("Нет ответа от VK. Повтор через 3 секунды.")
                        time.sleep(3)
                        continue
                    for event in events:
                        process(event)
            finally:
                poll.session.close()
            return

        # Сеанс первого клиента теперь используется только приёмником.
        # Отправка работает со своим HTTP-сеансом в главном потоке.
        with _Session() as outgoing:
            sender = VkApi(token=settings.vk_token, api_version="5.199", session=outgoing)
            send = VkSender(sender).send
            scheduler.send = send
            listen_with_clock(poll, scheduler, process)


def listen_with_clock(poll, scheduler, process):
    """Long Poll может ждать десятки секунд. Только он уходит в фоновый поток.
    Работа с базой, ручные запросы и таймер остаются последовательными.
    """
    inbox = Queue(maxsize=256)
    stop = Event()

    def receive():
        """Передаёт события из Long Poll в очередь. Не обращается к SQLite из потока приёма."""
        try:
            while not stop.is_set():
                try:
                    for event in poll.check():
                        while not stop.is_set():
                            try:
                                inbox.put(event, timeout=1)
                                break
                            except Full:
                                continue
                except Exception as exc:
                    logger.warning("Сбой Long Poll (%s)", type(exc).__name__)
                    stop.wait(3)
        finally:
            poll.session.close()

    reader = Thread(target=receive, name="vk-reader", daemon=True)
    reader.start()
    next_check = 0
    try:
        while True:
            try:
                process(inbox.get(timeout=1))
                # Перед рассылкой обрабатываем уже поступившие команды, включая «стоп».
                for _ in range(31):
                    process(inbox.get_nowait())
            except Empty:
                pass
            if time.monotonic() >= next_check:
                try:
                    scheduler.tick()
                except Exception as exc:
                    logger.error("Сбой планировщика (%s)", type(exc).__name__)
                next_check = time.monotonic() + 1
    finally:
        stop.set()
        reader.join(timeout=2)
