from collections import Counter

from backend.app.agents.contracts import EraRequest
from backend.app.agents.tools import ROLE_TOOLS
from backend.app.catalog.repository import CatalogRepository
from backend.app.catalog.seed import SEED_DATA, seed_catalog


def test_seed_catalog(tmp_path):
    repository = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    assert seed_catalog(repository) == 4

    for _, country, year, _, _, _ in SEED_DATA:
        request = EraRequest(
            country_key=country,
            year=year,
        )

        assert len(repository.find_recordings(request)) == 1
        assert repository.find_evidence(request, "historian")
        assert repository.find_evidence(request, "musicologist")


def test_seed_is_idempotent(tmp_path):
    repository = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    seed_catalog(repository)
    seed_catalog(repository)

    for _, country, year, _, _, materials in SEED_DATA:
        request = EraRequest(
            country_key=country,
            year=year,
        )

        assert len(repository.find_recordings(request)) == 1

        expected = Counter(material[0] for material in materials)
        actual = {
            role: len(repository.find_evidence(request, role))
            for role in ROLE_TOOLS
        }
        assert sum(actual.values()) == len(materials)
        assert all(count == expected[role] for role, count in actual.items())


def test_seed_does_not_invent_missing_years(tmp_path):
    repository = CatalogRepository(
        str(tmp_path / "catalog.db")
    )

    seed_catalog(repository)

    request = EraRequest(
        country_key="US",
        year=1960,
    )

    assert repository.find_recordings(request) == []
