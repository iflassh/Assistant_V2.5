"""Проверка двух методов ПоискКино по одному ID. Без базы, VK и вывода ключа."""
import argparse
from datetime import datetime

from modules.movies.client import LOCAL, MovieApiClient, MovieApiError
from modules.movies.config import load_movie_settings
from modules.movies.services.digital import describe


def main():
    """Показывает только поля, участвующие в решении об уведомлении."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", type=int, help="Число из строки ID на карточке фильма")
    mid = parser.parse_args().id
    if not 0 < mid < 2**63:
        parser.error("Нужен положительный ID")
    settings = load_movie_settings()
    if not settings.api_key:
        parser.error("Укажи POISK_KINO_API_KEY в .env")
    client = MovieApiClient(settings)
    try:
        cards = client.digital_dates([mid])
        card = next((r for r in cards if isinstance(r, dict) and r.get("id") == mid), None)
        if card is None:
            raise SystemExit("В ответе нет карточки с этим ID.")
        premiere = card.get("premiere")
        raw = premiere.get("digital") if isinstance(premiere, dict) else None
        print("premiere.digital:", raw)
        options = client.viewing_options([mid])
        option = next((r.get("viewOption") for r in options
                       if isinstance(r, dict) and r.get("movieId") == mid), None)
        if isinstance(option, dict):
            print("Статус:", option.get("purchasabilityStatus"))
            print("Виды доступа:", option.get("monetizationModels"))
        else:
            print("Нет данных о вариантах просмотра.")
        print(describe(datetime.now(LOCAL).date().isoformat(), raw, option)[0])
    except MovieApiError as error:
        # Не печатаем полный сетевой запрос и заголовки с ключом.
        raise SystemExit(f"{error} ({type(error.__cause__).__name__})") from None


if __name__ == "__main__":
    main()
