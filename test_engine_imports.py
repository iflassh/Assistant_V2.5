"""Быстрая проверка связей между файлами: python test_engine_imports.py. Если путь импорта
изменился или сломалась зависимость, Python остановится до строки с сообщением. Сам подбор
здесь не запускается.
"""

# from ... import ... ищет указанный объект и делает имя доступным в этом файле. В этом
# тесте цель — сам факт успешного импорта трёх компонентов.
from modules.movies.services.engine import MovieRecommendationEngine
from modules.movies.services.filters import filter_movies
from modules.movies.services.preferences import GenrePreferenceStrategy

# До этой строки дойдём только если все три импорта завершились. Это не тест результатов
# стратегии или доступности API.
print("Все импорты работают!")
