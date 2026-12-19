from pydantic import TypeAdapter, ValidationError

from backend.app.agents.context import (
    ContextBuilder,
    ContextSnapshot,
)

from backend.app.agents.contracts import (
    EraRequest,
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
        request: EraRequest,
        role: Role,
    ):
        self.context_builder = context_builder
        self.request = request
        self.role = TypeAdapter(Role).validate_python(role)

    @property
    def allowed_tool(self) -> str:
        return ROLE_TOOLS[self.role]

    def definitions(self) -> list[dict]:
        """Описание доступных инструментов для LLM."""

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
                            "minimum": 1960,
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
            requested_era = EraRequest.model_validate(
                arguments
            )
        except ValidationError:
            raise ToolCallError(
                "INVALID_ARGUMENTS"
            ) from None

        if requested_era != self.request:
            raise ToolCallError("SCOPE_VIOLATION")

        return self.context_builder.build(
            self.request,
            self.role,
        )