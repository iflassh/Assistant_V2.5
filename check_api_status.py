"""Отдельная диагностика ПоискКино. Запуск: python check_api_status.py. Помогает отличить
«доступен ли простой запрос?» от «удался ли конкретный подбор в боте?». VK и база не
используются.
"""

from modules.movies.config import load_movie_settings
from modules.movies.client import MovieApiClient


def main():
    """Загружает настройки фильмов, делает один диагностический запрос и печатает результат.
    При сообщении о проблеме функция просто заканчивается: код завершения 0 сам по себе не
    означает успешный HTTP-ответ.
    """
    print("=" * 50)
    print("Проверка API фильмов")
    print("=" * 50)

    # Загружаем настройки модуля фильмов
    settings = load_movie_settings()
    print(f"Base URL: {settings.base_url}")
    # Выводим только наличие ключа. Даже при отладке его значение не должно попадать на
    # скриншот или в журнал.
    print(f"API ключ: {'задан' if settings.api_key else 'не задан'}")
    print("-" * 50)

    # Создаём клиент и проверяем
    client = MovieApiClient(settings)
    # health_check() возвращает объект с is_ok, сообщением и, если удалось получить ответ,
    # HTTP-статусом. Результат не является списком фильмов.
    result = client.health_check()

    if result.is_ok:
        print(f"✅ {result.message}")
        # 401 — сервер ответил, но не принял авторизацию; при таймауте код ответа может
        # отсутствовать. HTTP 200 в этой проверке не гарантирует, что следующий запрос не
        # задержится.
        if result.status_code:
            print(f"   HTTP статус: {result.status_code}")
        if result.response_time_ms:
            # Формат :.0f округляет время до целых миллисекунд только для вывода.
            print(f"   Время ответа: {result.response_time_ms:.0f}ms")
    else:
        print(f"❌ {result.message}")
        if result.status_code:
            print(f"   HTTP статус: {result.status_code}")
        # Это общие подсказки для разных причин. Начни с фактического сообщения
        # result.message выше.
        print("\nВозможные решения:")
        print("  1. Проверьте интернет-соединение")
        print("  2. Проверьте правильность base_url в .env")
        print("  3. Проверьте актуальность API-ключа")
        print("  4. Попробуйте позже (возможно, API временно недоступен)")

    print("=" * 50)


if __name__ == "__main__":
    main()
