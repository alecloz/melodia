"""Offline catalog data for tests that exercise all five research roles."""

from backend.app.agents.contracts import EraRequest
from backend.app.catalog.seed import SEED_DATA, seed_catalog


RECORDING_ID = "kino-1988"
ERA = EraRequest(country_key="RU", year=1988)
RECORDING = next(entry for entry in SEED_DATA if entry[0] == RECORDING_ID)

# The excerpts below are local test inputs. The example.org URLs are placeholders.
EXTRA_MATERIALS = [
    ("cultural_expert", "Кинопрокат", "https://example.org/cinema",
     "Фильм «Маленькая Вера» собрал 56 миллионов зрителей в СССР в 1988 году."),
    ("economist", "Индекс цен", "https://example.org/economy",
     "Госкомстат СССР публиковал индекс цен государственной и кооперативной торговли в 1988 году."),
    ("political_scientist", "Партийная конференция", "https://example.org/politics",
     "В 1988 году состоялась XIX партийная конференция КПСС."),
]
MATERIALS = [*RECORDING[-1], *EXTRA_MATERIALS]
EVIDENCE_IDS = {}
FACTS = {}
for index, (role, _title, _url, fragment) in enumerate(MATERIALS, start=1):
    EVIDENCE_IDS.setdefault(role, f"{RECORDING_ID}-E{index}")
    FACTS.setdefault(role, fragment)


def seed_full_era(repository):
    entries = [
        (*entry[:-1], MATERIALS) if entry[0] == RECORDING_ID else entry
        for entry in SEED_DATA
    ]
    seed_catalog(repository, entries)
