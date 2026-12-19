# Melodia — Agent Foundation

Дата: 19.12.2026.
Ветка: feature/007-agent-foundation.
Статус: IMPLEMENTED / PARTIALLY VALIDATED.

## Реализованные компоненты

- Оркестратор LangGraph.
- Агент-музыковед.
- Агент-историк.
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
    A[Country and Year] --> O[LangGraph]
    O --> M[Musicologist]
    O --> H[Historian]
    M --> C[Fan-in]
    H --> C
    C --> F[Fact Checker]
    E[(SQLite Evidence)] --> F
    F --> G[Publication Gate]
    G -->|Supported| P[Published Claims]
    G -->|Other verdict or failure| B[Blocked Claims]
    M -.-> L[Shared Request Limiter]
    H -.-> L
    F -.-> L
    L --> API[GigaChat API]
```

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

## Результаты тестирования

| Проверка | Результат |
|---|---|
| Полная регрессия | 288 passed in 18.44s |
| Live Musicologist | PASS |
| Live Graph после ограничения запросов | 9/9 PASS |
| Live Fact Checker Evaluation | 3/3 PASS |
| Live Pipeline | 10/10 PASS |

## Live Pipeline: England, 1975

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

- Полноценная агентная архитектура ещё не завершена.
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

## Следующая итерация

Последовательное подключение культуролога, экономиста и политолога.
Проверка каждой новой роли в Fake и Live режимах.
