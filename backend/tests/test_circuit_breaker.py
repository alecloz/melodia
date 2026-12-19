from unittest.mock import Mock

import pytest

from backend.app.music.resilience import CircuitBreaker
from backend.app.music.exceptions import (
    ProviderUnavailableError,
    ProviderConfigurationError,
)


def test_closed_state():
    """CLOSED: успешные запросы разрешены."""
    breaker = CircuitBreaker()
    operation = Mock(return_value="OK")

    assert breaker.execute(operation) == "OK"
    assert breaker.failures == 0
    assert breaker.opened_at is None
    operation.assert_called_once()


def test_open_after_failures():
    """OPEN: после трёх сбоев запросы блокируются."""
    breaker = CircuitBreaker()
    operation = Mock(side_effect=ProviderUnavailableError())

    for _ in range(3):
        with pytest.raises(ProviderUnavailableError):
            breaker.execute(operation)

    assert breaker.opened_at is not None

    with pytest.raises(
        ProviderUnavailableError,
        match="Circuit breaker is open",
    ):
        breaker.execute(operation)

    assert operation.call_count == 3


def test_recovery_success(monkeypatch):
    """HALF-OPEN: успешный пробный запрос закрывает цепь."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("time.monotonic", clock)

    breaker = CircuitBreaker(failure_threshold=1)
    operation = Mock(side_effect=[
        ProviderUnavailableError(),
        "OK",
    ])

    with pytest.raises(ProviderUnavailableError):
        breaker.execute(operation)

    # Имитируем истечение 60 секунд без реального ожидания.
    clock.return_value = 160.0

    assert breaker.execute(operation) == "OK"
    assert breaker.opened_at is None
    assert breaker.failures == 0


def test_recovery_failure(monkeypatch):
    """HALF-OPEN: повторный сбой продлевает блокировку."""
    clock = Mock(return_value=100.0)
    monkeypatch.setattr("time.monotonic", clock)

    breaker = CircuitBreaker(failure_threshold=1)
    operation = Mock(side_effect=ProviderUnavailableError())

    with pytest.raises(ProviderUnavailableError):
        breaker.execute(operation)

    clock.return_value = 160.0

    with pytest.raises(ProviderUnavailableError):
        breaker.execute(operation)

    assert breaker.opened_at == 160.0

    with pytest.raises(
        ProviderUnavailableError,
        match="Circuit breaker is open",
    ):
        breaker.execute(operation)

    assert operation.call_count == 2


def test_success_resets_failures():
    """Успешный запрос сбрасывает счётчик сбоев."""
    breaker = CircuitBreaker()
    operation = Mock(side_effect=[
        ProviderUnavailableError(),
        "OK",
    ])

    with pytest.raises(ProviderUnavailableError):
        breaker.execute(operation)

    assert breaker.failures == 1
    assert breaker.execute(operation) == "OK"
    assert breaker.failures == 0


def test_configuration_error():
    """Ошибка конфигурации не открывает Circuit Breaker."""
    breaker = CircuitBreaker()
    operation = Mock(side_effect=ProviderConfigurationError())

    with pytest.raises(ProviderConfigurationError):
        breaker.execute(operation)

    assert breaker.failures == 0
    assert breaker.opened_at is None


@pytest.mark.parametrize("threshold, timeout", [
    (0, 60),
    (-1, 60),
    (3, 0),
    (3, -1),
])
def test_invalid_configuration(threshold, timeout):
    """Проверка некорректных параметров."""
    with pytest.raises(ValueError):
        CircuitBreaker(threshold, timeout)