from pydantic import TypeAdapter, ValidationError

from backend.app.agents.context import (
    ContextBuilder,
    ContextSnapshot,
)

from backend.app.agents.contracts import (
    ClassicalRequest,
    ClassicalScope,
    EraRequest,
    ResearchScope,
    Role,
)


ROLE_TOOLS = {
    "musicologist": "search_catalog",
    "historian": "search_history",
    "cultural_expert": "search_culture",
    "economist": "search_economy",
    "political_scientist": "search_politics",
}


TOOL_DESCRIPTIONS = {
    "musicologist": "Find recordings and musical evidence",
    "historian": "Find historical events and evidence",
    "cultural_expert": "Find cultural evidence",
    "economist": "Find economic evidence",
    "political_scientist": "Find political evidence",
}


class ToolCallError(Exception):
    """Безопасная ошибка выполнения инструмента."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


class ToolRegistry:
    """Реестр разрешённых инструментов конкретного агента."""

    def __init__(
        self,
        context_builder: ContextBuilder,
        request: ResearchScope,
        role: Role,
    ):
        self.context_builder = context_builder
        self.request = request
        self.role = TypeAdapter(Role).validate_python(role)
        self._snapshot: ContextSnapshot | None = None

    def snapshot(self) -> ContextSnapshot:
        if self._snapshot is None:
            self._snapshot = self.context_builder.build(self.request, self.role)
        return self._snapshot

    @property
    def allowed_tool(self) -> str:
        return ROLE_TOOLS[self.role]

    def definitions(self) -> list[dict]:
        """Описание доступных инструментов для LLM."""
        if isinstance(self.request, ClassicalScope):
            return [{
                "name": self.allowed_tool,
                "description": TOOL_DESCRIPTIONS[self.role],
                "parameters": {
                    "type": "object",
                    "properties": {"work_id": {"type": "string", "enum": [self.request.work_id]}},
                    "required": ["work_id"],
                    "additionalProperties": False,
                },
            }]

        return [
            {
                "name": self.allowed_tool,
                "description": TOOL_DESCRIPTIONS[self.role],
                "parameters": {
                    "type": "object",
                    "properties": {
                        "country_key": {
                            "type": "string",
                            "enum": ["US", "ENGLAND", "RU"],
                        },
                        "year": {
                            "type": "integer",
                            "minimum": 1980,
                            "maximum": 2020,
                        },
                    },
                    "required": ["country_key", "year"],
                    "additionalProperties": False,
                },
            }
        ]

    def invoke(
        self,
        name: str,
        arguments: dict,
    ) -> ContextSnapshot:
        """Проверяет доступ и выполняет инструмент."""

        if name != self.allowed_tool:
            raise ToolCallError("TOOL_DENIED")

        if not isinstance(arguments, dict):
            raise ToolCallError("INVALID_ARGUMENTS")

        try:
            if isinstance(self.request, ClassicalScope):
                requested_era = ClassicalRequest.model_validate(arguments)
                expected = ClassicalRequest(work_id=self.request.work_id)
            else:
                requested_era = EraRequest.model_validate(arguments)
                expected = self.request
        except ValidationError:
            raise ToolCallError(
                "INVALID_ARGUMENTS"
            ) from None

        if requested_era != expected:
            raise ToolCallError("SCOPE_VIOLATION")

        return self.snapshot()
