"""Переход между форматом ПоискКино и нашим Python-кодом. Сеть знает про JSON, docs и
rating.kp; остальная программа получает список Movie. Начни с movie_from_card(), затем
прочитай fetch_movies() и _get_page().
"""

import logging
from collections import deque
from datetime import date, datetime, timedelta, timezone
from dataclasses import dataclass
from typing import List, Optional

import requests

from modules.movies.models import Movie
from modules.movies.config import MovieSettings
from modules.movies.services.filters import filter_movies, local_year

# Имя в logger указывает конкретный модуль; main.py настраивает общий уровень для modules.
logger = logging.getLogger(__name__)


class MovieApiError(Exception):
    """Единый тип ошибки источника фильмов. Engine ловит именно его и проверяет локальный
    каталог; детали исходной ошибки сохраняются в цепочке исключений там, где использовано
    raise ... from.
    """


@dataclass
class ApiHealthResult:
    """Отчёт диагностического запроса: успех или неудача, текст, код HTTP и время до заголовков
    ответа, если они известны. При таймауте код и время могут остаться None.
    """
    is_ok: bool
    message: str
    # Optional[int] означает «целое число либо None». None — данных нет; это не то же
    # самое, что HTTP-статус 0.
    status_code: Optional[int] = None
    response_time_ms: Optional[float] = None


def _text(value) -> str:
    """Возвращает строку без крайних пробелов. Если поле отсутствует или вместо текста пришло
    другое значение, возвращает пустую строку — так можно попробовать запасное название.
    """
    return value.strip() if isinstance(value, str) else ""


# В V1.7 дни считаем по Волгограду (UTC+3), независимо от часов компьютера.
LOCAL = timezone(timedelta(hours=3))


def russian_date(value) -> str | None:
    """Дата без времени уже календарная; момент со смещением переводим в UTC+3."""
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if stamp.tzinfo:
            stamp = stamp.astimezone(LOCAL)
        return stamp.date().isoformat()
    except (ValueError, OverflowError):
        return None


def read_rating(ratings, source):
    """Берём оценку одной площадки. Ноль и неизвестные значения не участвуют в сравнении."""
    value = ratings.get(source) if isinstance(ratings, dict) else None
    return float(value) if type(value) in (float, int) and 0 < value <= 10 else None


def read_integer(value):
    """Число голосов может прийти строкой. Не округляем дроби и не принимаем True за 1."""
    if isinstance(value, str):
        value = value.strip()
        if value.isascii() and value.isdigit() and len(value) <= 19:
            value = int(value)
    if type(value) is float and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else None


def movie_from_card(card: dict) -> Optional[Movie]:
    """Переводит словарь одного фильма в Movie. Для создания нужны положительный целый id и
    непустое name либо alternativeName. При отсутствии обязательных данных возвращает None:
    другие карточки страницы остаются пригодными.
    """
    # card.get отличается от card['id']: отсутствие ключа возвращает None вместо KeyError.
    # У неполной карточки мы можем спокойно проверить остальные поля.
    movie_id = card.get("id")
    # Пример: если 'name' отсутствует, а 'alternativeName' равно 'Дюна', то в movie.title
    # попадёт 'Дюна'. Внутренняя модель не обязана повторять имена из API.
    title = _text(card.get("name")) or _text(card.get("alternativeName"))
    # type(...) is int также исключает True/False: в Python bool — подтип int, но
    # логическое значение не является ID фильма.
    if type(movie_id) is not int or movie_id <= 0 or not title:
        return None

    # Поля вложены: например, {'rating': {'kp': 8.6}}. Страхуемся от null, который после
    # разбора JSON стал Python-значением None.
    ratings = card.get("rating")
    votes = card.get("votes")
    if not isinstance(votes, dict):
        votes = {}
    genres = []
    raw_genres = card.get("genres")
    # Карточка хранит жанры как список словарей; модель Movie — как список строк. Пустые
    # имена пропускаем.
    if isinstance(raw_genres, list):
        for item in raw_genres:
            if isinstance(item, dict) and _text(item.get("name")):
                genres.append(item["name"].strip())
    poster = card.get("poster")
    premiere = card.get("premiere")
    year = card.get("year")
    # Именованные аргументы связывают поля модели со значениями из API. Внешний ключ 'id'
    # станет внутренним полем kinopoisk_id.
    return Movie(
        kinopoisk_id=movie_id, title=title,
        # У аниме один тип может означать и сериал, и полный метр.
        type="tv-series" if card.get("isSeries") is True else (_text(card.get("type")) or "unknown"),
        # Если оценка не число или вне диапазона, используем 0.0. Это «нет пригодной
        # оценки», а не оценка зрителей. Фильтр качества такую запись отсечёт.
        rating=read_rating(ratings, "kp") or 0.0,
        votes=read_integer(votes.get("kp")) or 0,
        rating_imdb=read_rating(ratings, "imdb"),
        votes_imdb=read_integer(votes.get("imdb")),
        rating_tmdb=read_rating(ratings, "tmdb"),
        votes_tmdb=read_integer(votes.get("tmdb")),
        # Нулевая продолжительность не говорит, что фильм короткометражный.
        duration_minutes=read_integer(card.get("movieLength")) or None,
        genres=genres,
        description=_text(card.get("description")),
        year=year if type(year) is int and 1800 <= year <= 9999 else None,
        premiere_ru=russian_date(premiere.get("russia")) if isinstance(premiere, dict) else None,
        poster_url=_text(poster.get("url")) if isinstance(poster, dict) else "",
    )


def movies_from_cards(cards: list[dict]) -> list[Movie]:
    """Преобразует список сырых записей в список Movie. Элементы, которые не являются словарями
    или не содержат ID и названия, в результат не попадут.
    """
    movies = []
    for card in cards:
        # continue пропускает только текущий элемент; return завершил бы обработку всей
        # страницы.
        if not isinstance(card, dict):
            continue
        movie = movie_from_card(card)
        if movie is not None:
            # append() меняет список на месте и возвращает None. Здесь нельзя писать movies
            # = movies.append(movie).
            movies.append(movie)
    return movies


class MovieApiClient:
    """Знает адрес, авторизацию и формат ПоискКино. check_api_status.py использует
    health_check() для диагностики; Engine использует fetch_movies() для получения
    кандидатов.
    """

    def __init__(self, settings: MovieSettings):
        """Сохраняет настройки для повторных запросов. Создание клиента само по себе не
        обращается в интернет.
        """
        self._settings = settings
        self._base_url = settings.base_url.rstrip("/")  # Убираем слэш в конце
        self._api_key = settings.api_key
        # Один timeout применяется к установлению соединения и к ожиданию данных при
        # чтении. Это не общий секундомер загрузки всех страниц.
        self._timeout = 10

    def _build_headers(self) -> dict:
        """Готовит HTTP-заголовки: просим JSON и, если имеется ключ, передаём его в X-API-Key.
        Полный словарь заголовков не выводим в журнал.
        """
        headers = {
            "Accept": "application/json",
        # Accept описывает желаемый ответ. Заголовок с ключом отдельный: обычный curl без
        # него может вернуть 401 при работающем боте.
        }
        if self._api_key:
            headers["X-API-Key"] = self._api_key
        return headers

    def health_check(self) -> ApiHealthResult:
        """Проверяет один простой запрос к /movie с limit=1. Возвращает ApiHealthResult, а не
        фильмы. Проверка структуры допускает пустой список docs: это нормальный формат
        ответа.
        """
        url = f"{self._base_url}/movie"

        try:
            # Делаем тестовый запрос с минимальными параметрами
            response = requests.get(
                url,
                headers=self._build_headers(),
                params={"limit": 1},  # Просим один фильм для проверки
                timeout=self._timeout,
            )

            # elapsed измеряет интервал до получения заголовков ответа. Умножаем секунды на
            # 1000, чтобы показать миллисекунды.
            response_time = response.elapsed.total_seconds() * 1000

            # --- Проверяем HTTP-статус ---
            # Сначала различаем ответы самого сервера: нет авторизации (401), недостаточно
            # прав (403), путь не найден (404), лимит (429), ошибка сервера (5xx).
            if response.status_code == 401:
                return ApiHealthResult(
                    is_ok=False,
                    message="API-ключ недействителен или отсутствует (401 Unauthorized)",
                    status_code=401,
                    response_time_ms=response_time,
                )

            if response.status_code == 403:
                return ApiHealthResult(
                    is_ok=False,
                    message="Доступ запрещён. Проверьте права API-ключа (403 Forbidden)",
                    status_code=403,
                    response_time_ms=response_time,
                )

            if response.status_code == 404:
                return ApiHealthResult(
                    is_ok=False,
                    message=f"Неверный URL: {url} (404 Not Found). Проверьте base_url.",
                    status_code=404,
                    response_time_ms=response_time,
                )

            if response.status_code == 429:
                return ApiHealthResult(
                    is_ok=False,
                    message="Превышен лимит запросов к API (429 Too Many Requests)",
                    status_code=429,
                    response_time_ms=response_time,
                )

            if response.status_code >= 500:
                return ApiHealthResult(
                    is_ok=False,
                    message=f"Ошибка на стороне сервера API ({response.status_code})",
                    status_code=response.status_code,
                    response_time_ms=response_time,
                )

            # --- Проверяем, что ответ — валидный JSON ---
            try:
                # response.json() разбирает текст в объекты Python. Даже получив
                # HTTP-ответ, нельзя предполагать, что в нём JSON нужной формы.
                data = response.json()
            except ValueError:
                return ApiHealthResult(
                    is_ok=False,
                    message=f"API вернул не JSON. HTTP {response.status_code}.",
                    status_code=response.status_code,
                    response_time_ms=response_time,
                )

            # Здесь важны три независимые вещи: статус приемлем, верхний уровень — словарь,
            # а docs — список. Пустой список не равен ошибке формата.
            if not response.ok or not isinstance(data, dict) or not isinstance(data.get("docs"), list):
                return ApiHealthResult(
                    is_ok=False,
                    message="API вернул ошибку или в ответе нет списка docs",
                    status_code=response.status_code,
                    response_time_ms=response_time,
                )

            # Если дошли сюда — всё хорошо
            return ApiHealthResult(
                is_ok=True,
                message=f"API доступен. Время ответа: {response_time:.0f}ms",
                status_code=response.status_code,
                response_time_ms=response_time,
            )

        # При сетевом таймауте нет подтверждённого HTTP-статуса в этом отчёте. Это другой
        # случай, чем ответ сервера 401.
        except requests.exceptions.Timeout:
            return ApiHealthResult(
                is_ok=False,
                message=f"API не отвечает в течение {self._timeout} секунд (таймаут)",
            )

        except requests.exceptions.ConnectionError:
            return ApiHealthResult(
                is_ok=False,
                message="Не удалось подключиться к API. Проверьте интернет и base_url.",
            )

        except requests.exceptions.RequestException as e:
            return ApiHealthResult(
                is_ok=False,
                message=f"Неизвестная ошибка при запросе к API: {e}",
            )

    # Звёздочка в подписи отделяет параметры только по имени: fetch_movies(limit=100,
    # needed=3). Так трудно перепутать размер запаса и цель.
    def fetch_movies(self, limit: int = 100, *, exclude_ids: set[int] | None = None,
                     needed: int | None = None) -> List[Movie]:
        """Чередуем страницы популярных фильмов КП и IMDb, не требуя оценку КП."""
        if limit <= 0:
            return []
        if not self._api_key:
            raise MovieApiError("не задан POISK_KINO_API_KEY")
        year = local_year()
        common = {
            "limit": 50, "type": ["movie", "cartoon", "anime"], "isSeries": "false",
            "year": f"{year-self._settings.evening_years}-{year}",
            "sortType": "-1",
            "selectFields": ["id", "name", "alternativeName", "rating", "votes",
                             "genres", "type", "isSeries", "description", "poster", "year",
                             "premiere", "movieLength"],
        }
        # В очереди сначала обе первые страницы, затем их продолжения. Курсор
        # действует только для той сортировки, с которой его выдал сервер.
        queue = deque([("votes.kp", None), ("votes.imdb", None)])
        seen = set(exclude_ids or ())
        visited = set()
        movies = []
        target = limit if needed is None else min(limit, max(needed, 1))
        while queue and len(visited) < 10:
            field, cursor = queue.popleft()
            if (field, cursor) in visited:
                continue
            visited.add((field, cursor))
            params = dict(common, sortField=field)
            if cursor:
                params["next"] = cursor
            try:
                page = self._get_page(params)
            except MovieApiError:
                if not movies:
                    raise
                logger.warning("Дополнительная выборка недоступна, использую полученные фильмы.")
                break
            for movie in filter_movies(movies_from_cards(page["docs"]), self._settings):
                if movie.kinopoisk_id not in seen:
                    seen.add(movie.kinopoisk_id)
                    movies.append(movie)
                    if len(movies) == limit:
                        return movies
            nxt = page.get("next")
            if page.get("hasNext") and isinstance(nxt, str) and nxt:
                queue.append((field, nxt))
            # Не перебираем весь каталог: после двух выборок добираем только при нехватке.
            if len(visited) >= 2 and len(movies) >= target:
                break
        return movies

    def fetch_releases(self, today: date) -> list[Movie]:
        """Новые премьеры ищем отдельно от топа. Не отсеиваем низкие голоса при загрузке:
        через неделю у фильма может появиться достаточно оценок.
        """
        if not self._api_key:
            raise MovieApiError("Нет ключа каталога")
        start = today - timedelta(days=29)
        params = {
            "limit": 100, "type": ["movie", "tv-series"],
            "premiere.russia": f"{start:%d.%m.%Y}-{today:%d.%m.%Y}",
            "sortField": "premiere.russia", "sortType": "-1",
            "selectFields": ["id", "name", "alternativeName", "type", "year", "premiere",
                             "genres", "rating", "votes", "description", "poster", "movieLength"],
        }
        found, seen = {}, set()
        for _ in range(10):
            page = self._get_page(params.copy())
            for movie in movies_from_cards(page["docs"]):
                if (movie.type in ("movie", "tv-series") and movie.premiere_ru
                        and start.isoformat() <= movie.premiere_ru <= today.isoformat()):
                    found[movie.kinopoisk_id] = movie
            cursor = page.get("next")
            if not page.get("hasNext"):
                return list(found.values())
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise MovieApiError("Некорректное продолжение каталога")
            seen.add(cursor)
            params["next"] = cursor
        # Неполная выборка не должна затирать прежний полный снимок.
        raise MovieApiError("Превышено окно в 10 страниц")

    def ratings_by_id(self, ids):
        """Для ручной проверки старых карточек: один запрос по ID, без порога рейтинга."""
        page = self._get_page({"id": list(ids), "limit": len(ids),
                               "selectFields": ["id", "name", "alternativeName", "rating",
                                                "votes", "movieLength", "type"]})
        return [m for m in movies_from_cards(page["docs"]) if m.kinopoisk_id in ids]

    def digital_dates(self, ids):
        """Берём свежие даты по ID, без порога рейтинга и ограничения возраста фильма."""
        return self._get_page({"id": list(ids), "limit": len(ids),
                               "selectFields": ["id", "premiere"]})["docs"]

    def viewing_options(self, ids):
        """Отдельный источник предложений Кинопоиска; доступ зависит от ключа."""
        return self._get_page({"movieId": list(ids)}, endpoint="view-option")["docs"]

    def _get_page(self, params: dict, *, endpoint="movie") -> dict:
        """Запрашивает одну страницу, проверяет HTTP, читает JSON и ожидает словарь со списком
        docs. Возвращает всю страницу, чтобы вызывающий код мог узнать про следующую.
        """
        try:
            response = requests.get(f"{self._base_url}/{endpoint}", params=params,
                                    headers=self._build_headers(), timeout=self._timeout)
            # Ответ 4xx/5xx становится исключением до разбора тела. Иначе, например, JSON
            # со служебным сообщением о 401 можно принять за каталог.
            response.raise_for_status()
            page = response.json()
        except requests.HTTPError as error:
            raise MovieApiError(f"ПоискКино: HTTP {error.response.status_code}") from error
        except (requests.RequestException, ValueError) as error:
            # from error сохраняет причину: из общей ошибки можно добраться до исходного
            # ReadTimeout или ошибки JSON через __cause__ в отладчике.
            raise MovieApiError("ПоискКино недоступен или вернул некорректный JSON") from error
        if not isinstance(page, dict) or not isinstance(page.get("docs"), list):
            raise MovieApiError("в ответе ПоискКино нет списка docs")
        return page
