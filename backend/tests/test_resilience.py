from unittest.mock import Mock, call

import pytest

from backend.app.music.resilience import retry
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderConfigurationError,
)


def test_success_without_retry():
    """Успешная операция выполняется один раз."""
    operation = Mock(return_value="OK")

    assert retry(operation) == "OK"
    assert operation.call_count == 1


def test_success_after_retry(monkeypatch):
    """Сервис восстанавливается после двух временных ошибок."""
    sleep = Mock()
    monkeypatch.setattr("time.sleep", sleep)

    operation = Mock(side_effect=[
        ProviderUnavailableError(),
        ProviderUnavailableError(),
        "OK",
    ])

    assert retry(operation) == "OK"
    assert operation.call_count == 3
    assert sleep.call_args_list == [call(1.0), call(2.0)]


def test_retry_exhausted(monkeypatch):
    """После исчерпания попыток возвращается исключение."""
    sleep = Mock()
    monkeypatch.setattr("time.sleep", sleep)

    operation = Mock(side_effect=ProviderUnavailableError())

    with pytest.raises(ProviderUnavailableError):
        retry(operation)

    assert operation.call_count == 3
    assert sleep.call_count == 2


def test_non_retryable_error():
    """Ошибка конфигурации не вызывает повторных запросов."""
    operation = Mock(side_effect=ProviderConfigurationError())

    with pytest.raises(ProviderConfigurationError):
        retry(operation)

    assert operation.call_count == 1


@pytest.mark.parametrize("attempts, delay", [
    (0, 1),
    (-1, 1),
    (3, -1),
])
def test_invalid_configuration(attempts, delay):
    """Некорректные параметры отклоняются до вызова операции."""
    operation = Mock()

    with pytest.raises(ValueError):
        retry(operation, attempts, delay)

    operation.assert_not_called()