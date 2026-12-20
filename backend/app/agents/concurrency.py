import time

from collections.abc import Callable
from contextlib import contextmanager
from threading import BoundedSemaphore


class RequestLimiter:
    """Ограничивает количество одновременных запросов."""

    def __init__(self, max_concurrent: int = 1):
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError("Invalid concurrency limit")

        self.max_concurrent = max_concurrent
        self._semaphore = BoundedSemaphore(max_concurrent)

    @contextmanager
    def acquire(self, timeout: float, checkpoint: Callable[[], None] | None = None):
        """Получает разрешение с учётом бюджета времени."""

        if timeout <= 0:
            raise TimeoutError("REQUEST_BUDGET_EXHAUSTED")

        started = time.monotonic()

        if checkpoint is None:
            acquired = self._semaphore.acquire(timeout=timeout)
        else:
            acquired = False
            while not acquired:
                checkpoint()
                left = timeout - (time.monotonic() - started)
                if left <= 0:
                    break
                acquired = self._semaphore.acquire(timeout=min(left, 0.1))

        if not acquired:
            raise TimeoutError("REQUEST_QUEUE_TIMEOUT")

        try:
            remaining = timeout - (
                time.monotonic() - started
            )

            if remaining <= 0:
                raise TimeoutError(
                    "REQUEST_BUDGET_EXHAUSTED"
                )

            yield remaining

        finally:
            self._semaphore.release()


# Общий ограничитель для всех экземпляров GigaChatLLM
# внутри одного процесса приложения.
GIGACHAT_LIMITER = RequestLimiter(max_concurrent=1)
