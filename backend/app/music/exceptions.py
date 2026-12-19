class MusicProviderError(Exception):
    """Базовая ошибка музыкального провайдера."""


class ProviderUnavailableError(MusicProviderError):
    """Сервис временно недоступен: 503, timeout и т. д."""


class ProviderRateLimitError(ProviderUnavailableError):
    """Превышен лимит запросов."""


class ProviderConfigurationError(MusicProviderError):
    """Некорректная конфигурация провайдера."""


class ProviderResponseError(MusicProviderError):
    """Некорректный или неожиданный ответ API."""