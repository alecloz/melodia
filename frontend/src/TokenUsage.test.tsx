import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { Era, Research } from './api'
import { ExpandedLab } from './Lab'

const era: Era = { country_key: 'RU', year: 2018 }

afterEach(cleanup)

it.each([
  {
    name: 'полный расход обоих провайдеров', calls: 10, text: '85 / 35 / 120',
    usage: { prompt_tokens: 85, completion_tokens: 35, total_tokens: 120, measured_calls: 10, complete: true },
  },
  {
    name: 'частичный расход', calls: 11, text: '35 / — / 35 (неполные данные, 5/11 вызовов с метриками)',
    usage: { prompt_tokens: 35, completion_tokens: null, total_tokens: 35, measured_calls: 5, complete: false },
  },
  { name: 'провайдеры не вернули расход', calls: 10, text: 'Нет данных', usage: null },
  {
    name: 'нулевой расход из кэша', calls: 0, text: '0 / 0 / 0',
    usage: { prompt_tokens: 0, completion_tokens: 0, total_tokens: 0, measured_calls: 0, complete: true },
  },
])('AI Lab отображает $name', ({ usage, calls, text }) => {
  const result: Research = {
    ...era, run_id: 'usage-test', status: 'ok', verification_status: 'ok',
    published_claims: [], agents: [], agent_trace: [], context_inspector: [],
    elapsed_ms: 10, model_calls: calls, tool_calls: 0, blocked_claims: 0, token_usage: usage,
  }
  render(<ExpandedLab era={era} cancel={vi.fn()} onCacheCleared={vi.fn()}
    investigation={{ result, runId: result.run_id, entries: [], trace: [], error: '' }} />)
  expect(screen.getByText('Токены входа / выхода / всего').nextElementSibling?.textContent).toBe(text)
})
