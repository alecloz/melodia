# Melodia — Agent Foundation

Дата: 19.12.2026.
Ветка: feature/007-agent-foundation.
TASK-007.7 · AWAITING_HUMAN_REVIEW. [Отчёт, воспроизведение и источники](reviews/TASK-007.7_REPORT.md).

## Реализованные компоненты

- Оркестратор LangGraph.
- Агент-музыковед.
- Агент-историк.
- Культуролог, экономист и политолог.
- Агент-фактчекер.
- GigaChat Live LLM.
- FakeLLM.
- Agent Harness.
- Context Builder.
- Tool Registry.
- Structured Output.
- Agent Trace для предметных агентов.
- SQLite Evidence Catalog.
- Shared Request Limiter.
- Publication Gate.

## Архитектурная схема

```mermaid
flowchart TD
    A["EraRequest · страна и год"] --> O["LangGraph · Fan-out"]
    O --> M["Музыковед · search_catalog"]
    O --> H["Историк · search_history"]
    O --> C["Культуролог · search_culture"]
    O --> E["Экономист · search_economy"]
    O --> P["Политолог · search_politics"]
    M & H & C & E & P --> J["collect · Fan-in по ролям"]
    M & H & C & E & P -.-> R["В каждой ветви свой Harness и ToolRegistry"]
    R --> B["ContextBuilder · страна, год, роль"]
    B --> D[("SQLite")]
    J --> F["verify · FactChecker по каждому тезису"]
    F --> D
    R & F -.-> L["Live · общий лимит 1"]
    L --> API["GigaChat с TLS"]
    F --> G{"Publication Gate"}
    G -->|supported и валидные ссылки| Y["published_claims"]
    G -->|остальные| N["Без публикации"]
    Y & N --> Z["ResearchResult · статусы и трассы"]
```

Состав фиксируется при сборке графа. По умолчанию запускаются все пять ролей. Параметр `active_roles` сохраняет старые тестовые конфигурации. Каждая ветвь получает только свой системный запрос, EraRequest и схему одного поиска. ContextBuilder собирает материалы при вызове инструмента. Без подключённого FactChecker статус проверки `not_run`, публикация пуста.

Для ENGLAND 1975 в seed добавлены фильм Tommy (BFI), британский RPI (ONS) и результат референдума в Англии (Commons Library). ID записей доступны только музыковеду. При отсутствии материалов допустим `empty`, при ошибке создания модели сохраняются результаты остальных ветвей.

## Агентные паттерны

| Паттерн | Реализация |
|---|---|
| Orchestrator-Workers | Координация предметных агентов через LangGraph |
| Parallelization | Fan-out / Fan-in |
| Evaluator | Смысловая проверка утверждений |
| Tool Calling | Вызов инструментов поиска |
| Guardrails | Проверка контрактов и Publication Gate |

## Ключевые концепции

- Context Engineering: отбор, изоляция и ограничение контекста.
- Agent Harness: управление выполнением агента и проверка его результата.
- Grounding: привязка утверждений к свидетельствам.
- LLM-as-a-Judge: применение модели для смысловой оценки.
- Structured Output: получение структурированного ответа.
- Fail Closed: запрет публикации непроверенных результатов.
- Graceful Degradation: сохранение результатов успешных ветвей при частичном отказе.
- Request Limiter: контроль одновременных запросов к провайдеру.

## TASK-007.7 · Пять ветвей

19.12.2026 · 351 passed in 23.99s, pip check без конфликтов. Один Live-запуск GigaChat-2 на ENGLAND 1975 занял 34,00 с. Все пять ветвей и проверка завершились с `ok`. 10 обращений к модели для исследования, 6 для проверки, 5 поисков. Проверено и опубликовано 6 из 6 тезисов. Отрицательные исходы Publication Gate проверены отдельно через FakeLLM.

Архивный скрипт `backend.live_research` описывает прежний прогон. Для актуального Direct LLM см. [Evaluation рассказов](LLM-EVALUATION.md). Для обновления локального каталога используйте `.\.venv\Scripts\python.exe -m backend.app.catalog.seed`.

## Архив результатов до TASK-007.7 · Две ветви

| Проверка | Результат |
|---|---|
| Полная регрессия | 288 passed in 18.44s |
| Live Musicologist | PASS |
| Live Graph после ограничения запросов | 9/9 PASS |
| Live Fact Checker Evaluation | 3/3 PASS |
| Live Pipeline | 10/10 PASS |

### Live Pipeline: England, 1975

- Research status: ok.
- Verification status: ok.
- Research model calls: 4.
- Verification model calls: 3.
- Total model calls: 7.
- Research tool calls: 2.
- Generated claims: 3.
- Checked claims: 3.
- Published claims: 3.
- Blocked claims: 0.
- Elapsed: 15.61 sec.

## Обнаруженные дефекты

### DEF-007-01. TLS Certificate Verification

Решение: отдельный CA bundle.
Проверка TLS сохранена.
Авторизация GigaChat успешно подтверждена.

### DEF-007-02. Invalid Structured Output

Симптом: модель возвращала результат, не соответствующий JSON-контракту.

Решение: получение структурированного результата через submit_result.

Результат: успешный Live Smoke Test и регрессионные проверки.

### DEF-007-03. HTTP 429 при параллельных запросах

Симптом: одна из двух параллельных ветвей получала RateLimitError.

Локализация: ошибка воспроизведена независимо от LangGraph.

Решение: общий BoundedSemaphore на уровне GigaChat Adapter.
Оркестрация предметных агентов сохранена.

Результат: повторный Live Graph успешно прошёл 9/9 проверок.
Устранение подтверждено в проверенном сценарии.

## Ограничения

- Полный граф проверен в Live на одной паре страны и года.
- Каталог содержит ограниченный набор материалов.
- Фактчекер проверяет соответствие сохранённым свидетельствам.
- Независимая достоверность самих источников не гарантируется.
- Evaluation содержит только три Live-сценария.
- Семантическая проверка выполняется отдельно для каждого утверждения.
- Общий бюджет времени фактчекинга ещё не реализован.
- Семафор ограничивает запросы внутри одного процесса Python.
- Программная проверка чисел и дат требует реализации.
- Устойчивость фактчекера к Prompt Injection требует дополнительных проверок.
- Публичный API должен возвращать опубликованные, а не черновые утверждения.

## Приёмка

Работа остановлена на Human Review Gate до независимой проверки и решения владельца.
