import time
from collections.abc import Callable
from threading import Lock
from typing import TypeVar

from backend.app.music.exceptions import ProviderUnavailableError

T = TypeVar("T")


def retry(
    operation: Callable[[], T],
    max_attempts: int = 3,
    initial_delay: float = 1.0,
) -> T:
    """Повторяет операцию при временной недоступности сервиса."""

    if max_attempts < 1 or initial_delay < 0:
        raise ValueError("Invalid retry configuration")

    for attempt in range(max_attempts):
        try:
            return operation()

        except ProviderUnavailableError:
            # После последней попытки пробрасываем исключение.
            if attempt == max_attempts - 1:
                raise

            # Экспоненциально увеличиваем время ожидания.
            delay = initial_delay * (2 ** attempt)
            time.sleep(delay)

    raise RuntimeError("Unexpected retry state")


class CircuitBreaker:
    """Временно блокирует обращения к недоступному сервису."""

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout: float = 60.0,
    ):
        if failure_threshold < 1 or recovery_timeout <= 0:
            raise ValueError("Invalid circuit breaker configuration")

        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failures = 0
        self.opened_at: float | None = None
        self._lock = Lock()

    def execute(self, operation: Callable[[], T]) -> T:
        """Выполняет операцию, если обращения разрешены."""

        with self._lock:
            if self.opened_at is not None:
                elapsed = time.monotonic() - self.opened_at
                if elapsed < self.recovery_timeout:
                    raise ProviderUnavailableError(
                        "Circuit breaker is open"
                    )

        try:
            result = operation()

        except ProviderUnavailableError:
            with self._lock:
                self.failures += 1
                if self.failures >= self.failure_threshold:
                    self.opened_at = time.monotonic()

            raise

        # Успешный запрос восстанавливает нормальное состояние.
        with self._lock:
            self.failures = 0
            self.opened_at = None

        return result