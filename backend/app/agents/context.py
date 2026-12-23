import json

from dataclasses import dataclass

from pydantic import TypeAdapter

from backend.app.agents.contracts import ResearchScope, Role
from backend.app.agents.locator import addresses, creation_sources
from backend.app.catalog.repository import CatalogRepository


@dataclass(frozen=True)
class ContextSnapshot:
    """Снимок подготовленного контекста."""

    payload_json: str
    selected_evidence_ids: tuple[str, ...]
    selected_recording_ids: tuple[str, ...]
    excluded: tuple[tuple[str, str], ...]

    @property
    def size_bytes(self) -> int:
        return len(self.payload_json.encode("utf-8"))

    def trace_summary(self) -> dict:
        """Диагностика без полного содержимого материалов."""

        return {
            "size_bytes": self.size_bytes,
            "selected_evidence_ids": list(
                self.selected_evidence_ids
            ),
            "selected_recording_ids": list(
                self.selected_recording_ids
            ),
            "excluded": [
                {"id": item_id, "reason": reason}
                for item_id, reason in self.excluded
            ],
        }


class ContextBuilder:
    """Формирует ограниченный контекст для конкретной роли."""

    def __init__(
        self,
        repository: CatalogRepository,
        max_bytes: int = 12000,
    ):
        if type(max_bytes) is not int or max_bytes <= 0:
            raise ValueError("Invalid context budget")

        self.repository = repository
        self.max_bytes = max_bytes

    @staticmethod
    def _serialize(payload: dict) -> str:
        return json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    def _fits(self, payload: dict) -> bool:
        return (
            len(self._serialize(payload).encode("utf-8"))
            <= self.max_bytes
        )

    def build(
        self,
        request: ResearchScope,
        role: Role,
    ) -> ContextSnapshot:

        role = TypeAdapter(Role).validate_python(role)

        payload = {
            **request.model_dump(mode="json"),
            "role": role,
            "evidence": [],
            "recordings": [],
        }

        if not self._fits(payload):
            raise ValueError("Context budget too small")

        selected_evidence = []
        selected_recordings = []
        excluded = []

        materials = self.repository.find_evidence(
            request,
            role,
        )
        target = getattr(self.repository, "recording", None) if role == "musicologist" else None
        if target is not None:
            # Keep the song identity in the same byte budget as its citations.
            priority = set(creation_sources([item.model_dump() for item in materials]))
            materials = sorted(materials, key=lambda item: (item.evidence_id not in priority,
                                                            item.music_entity not in {"composition", "recording"}))

        for evidence in materials:

            if (
                evidence.country_key != request.country_key
                or evidence.year != request.year
                or evidence.role != role
            ):
                excluded.append(
                    (evidence.evidence_id, "scope_mismatch")
                )
                continue

            row = evidence.model_dump(mode="json")
            row["fragment_ids"] = addresses(evidence.evidence_id, evidence.fragment)
            if target is not None and evidence.evidence_id in priority:
                row["review_first"] = "composition_creation"
            payload["evidence"].append(row)
            if target is not None:
                ids = [row["evidence_id"] for row in payload["evidence"]
                       if row.get("music_entity") not in {"album", "artist"}]
                payload["recordings"] = [target.model_dump(mode="json", exclude={"approved_playback"}) | {
                    "evidence_ids": ids,
                }]
            fits = self._fits(payload)
            payload["recordings"] = []
            if not fits:
                payload["evidence"].pop()

                excluded.append(
                    (evidence.evidence_id, "context_limit")
                )
                continue

            selected_evidence.append(evidence.evidence_id)

        if role == "musicologist":

            context_recordings = getattr(self.repository, "context_recordings", None)
            recordings = (context_recordings(request, selected_evidence) if context_recordings is not None
                          else self.repository.find_recordings(request))

            for recording in recordings:

                if (
                    recording.country_key != request.country_key
                    or recording.release_year != request.year
                ):
                    excluded.append(
                        (recording.recording_id, "scope_mismatch")
                    )
                    continue

                if not set(recording.evidence_ids).issubset(
                    selected_evidence
                ):
                    excluded.append(
                        (
                            recording.recording_id,
                            "missing_evidence",
                        )
                    )
                    continue

                payload["recordings"].append(
                    recording.model_dump(mode="json", exclude={"approved_playback"})
                )

                if not self._fits(payload):
                    payload["recordings"].pop()

                    excluded.append(
                        (
                            recording.recording_id,
                            "context_limit",
                        )
                    )
                    continue

                selected_recordings.append(
                    recording.recording_id
                )

        bind_context = getattr(self.repository, "bind_context", None)
        if bind_context is not None:
            bind_context(role, [{k: v for k, v in row.items() if k not in {"fragment_ids", "review_first"}}
                                for row in payload["evidence"]])
        return ContextSnapshot(
            payload_json=self._serialize(payload),
            selected_evidence_ids=tuple(selected_evidence),
            selected_recording_ids=tuple(selected_recordings),
            excluded=tuple(excluded),
        )
