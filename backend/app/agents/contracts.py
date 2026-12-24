from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StringConstraints,
    model_validator,
)


Country = Literal["US", "ENGLAND", "RU"]

Role = Literal[
    "musicologist",
    "historian",
    "cultural_expert",
    "economist",
    "political_scientist",
]

Year = Annotated[int, Field(strict=True, ge=1960, le=2020)]

NonEmptyString = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1),
]


class AgentContract(BaseModel):
    """Базовый строгий контракт агентной системы."""

    model_config = ConfigDict(extra="forbid")


EraYear = Annotated[int, Field(strict=True, ge=1980, le=2020)]


class EraRequest(AgentContract):
    """Запрос на исследование страны и года."""

    country_key: Country
    year: EraYear


class ClassicalRequest(AgentContract):
    work_id: Literal[
        "moonlight", "eroica", "fifth", "nachtmusik", "symphony40",
        "magic-flute", "swan-lake", "overture1812", "nutcracker",
    ]


class ClassicalScope(ClassicalRequest):
    country_key: None = None
    year: int
    start_year: int | None = None
    country: str
    title: str
    composer: str


ResearchScope = EraRequest | ClassicalScope
MusicEntity = Literal["composition", "recording", "album", "artist", "classical_work"]
MusicCategory = Literal[
    "composition_creation", "recording_process", "musical_features", "premiere",
    "release", "popularity", "cultural_impact", "album_context",
]


class Evidence(AgentContract):
    """Материал, используемый для проверки утверждений."""

    evidence_id: NonEmptyString
    source_id: NonEmptyString
    country_key: Country
    year: Year
    role: Role
    fragment: NonEmptyString
    music_entity: MusicEntity | None = None
    music_recording_id: NonEmptyString | None = None


class ClassicalEvidence(Evidence):
    country_key: None = None
    year: int
    work_id: str


class Claim(AgentContract):
    """Отдельное проверяемое утверждение агента."""

    claim_id: NonEmptyString
    role: Role
    text: NonEmptyString
    evidence_ids: list[NonEmptyString] = Field(default_factory=list)
    recording_id: NonEmptyString | None = None
    music_entity: MusicEntity | None = None
    music_category: MusicCategory | None = None


class RoleResult(AgentContract):
    narrative: str = ""
    """Результат выполнения предметного агента."""

    role: Role

    status: Literal[
        "ok",
        "empty",
        "timeout",
        "denied",
        "invalid",
        "error",
    ]

    claims: list[Claim] = Field(default_factory=list)
    recording_ids: list[NonEmptyString] = Field(
        default_factory=list
    )
    reason_code: NonEmptyString | None = None

    @model_validator(mode="after")
    def validate_result(self):
        if self.status != "ok":
            if self.claims or self.recording_ids or self.narrative:
                raise ValueError(
                    "Unsuccessful result cannot contain findings"
                )

            if self.reason_code is None:
                raise ValueError(
                    "Unsuccessful result requires a reason"
                )

        if self.status == "ok":
            if not self.claims and not self.recording_ids and not self.narrative.strip():
                raise ValueError(
                    "Successful result requires findings"
                )

        if any(claim.role != self.role for claim in self.claims):
            raise ValueError("Claim role mismatch")

        return self


class Verdict(AgentContract):
    """Заключение фактчекера по отдельному утверждению."""

    claim_id: NonEmptyString

    status: Literal[
        "supported",
        "contradicted",
        "insufficient",
        "unverified",
    ]

    evidence_ids: list[NonEmptyString] = Field(
        default_factory=list
    )

    support_lines: list[StrictInt] = Field(default_factory=list)
    support_ids: list[str] = Field(default_factory=list)
    reason: NonEmptyString

    @model_validator(mode="after")
    def validate_evidence(self):
        if self.status in {"supported", "contradicted"}:
            if not self.evidence_ids:
                raise ValueError(
                    "Verdict requires evidence"
                )

        return self
