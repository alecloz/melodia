import pytest

from backend.app.music.cache import MusicCache


@pytest.fixture
def cache(tmp_path):
    """Изолированная база данных для каждого теста."""
    return MusicCache(
        db_path=str(tmp_path / "cache.db"),
        ttl=60,
    )


def test_cache_miss(cache):
    """Несуществующий ключ возвращает None."""
    assert cache.get("unknown") is None


def test_cache_hit(cache):
    """Сохранённые данные доступны для чтения."""
    data = {"title": "Bohemian Rhapsody"}

    cache.set("track", data)

    assert cache.get("track") == data


def test_update(cache):
    """Повторная запись обновляет значение."""
    cache.set("track", {"year": 1975})
    cache.set("track", {"year": 1976})

    assert cache.get("track") == {"year": 1976}


def test_expiration(cache, monkeypatch):
    """Просроченная запись недоступна."""
    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1000,
    )

    cache.set("track", {"title": "Queen"})

    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1060,
    )

    assert cache.get("track") is None


def test_cleanup(cache, monkeypatch):
    """Удаляются только просроченные записи."""
    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1000,
    )

    cache.set("expired", {"id": 1})

    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1030,
    )

    cache.set("active", {"id": 2})

    monkeypatch.setattr(
        "backend.app.music.cache.time.time",
        lambda: 1060,
    )

    assert cache.cleanup() == 1
    assert cache.get("expired") is None
    assert cache.get("active") == {"id": 2}


def test_persistence(tmp_path):
    """Данные сохраняются между экземплярами кэша."""
    path = str(tmp_path / "cache.db")

    MusicCache(path).set("track", {"year": 1975})

    assert MusicCache(path).get("track") == {"year": 1975}


def test_unicode(cache):
    """Корректное хранение кириллицы."""
    data = {"artist": "Кино", "title": "Группа крови"}

    cache.set("track", data)

    assert cache.get("track") == data


def test_key_isolation(cache):
    """Разные ключи не перезаписывают друг друга."""
    cache.set("youtube:queen", [1])
    cache.set("rutube:queen", [2])

    assert cache.get("youtube:queen") == [1]
    assert cache.get("rutube:queen") == [2]


def test_sql_injection(cache):
    """SQL-инъекция обрабатывается как обычный ключ."""
    key = "'; DROP TABLE music_cache; --"

    cache.set(key, {"safe": True})
    cache.set("normal", {"id": 1})

    assert cache.get(key) == {"safe": True}
    assert cache.get("normal") == {"id": 1}


@pytest.mark.parametrize("ttl", [0, -1])
def test_invalid_ttl(tmp_path, ttl):
    """Некорректный TTL отклоняется."""
    with pytest.raises(ValueError):
        MusicCache(
            str(tmp_path / "cache.db"),
            ttl=ttl,
        )