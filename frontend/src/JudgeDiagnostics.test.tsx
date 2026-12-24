import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { Era, Research } from './api'
import { ExpandedLab, Lab } from './Lab'
import type { Investigation } from './useInvestigation'

afterEach(cleanup)

it.each(['fresh', 'cache'] as const)('shows judge diagnostics only in AI Lab (%s)', origin => {
  const era: Era = { country_key: 'RU', year: 2018 }
  const original = 'Исходный рассказ об эпохе.'
  const reason = 'JUDGE_EDITORIAL_COMMENT'
  const result: Research = {
    ...era, run_id: 'judge-test', status: 'partial', verification_status: 'failed',
    narratives: [{
      role: 'historian', text: original, review_status: 'unchecked',
      review_reason: reason, sources: [], origin,
    }],
    published_claims: [], agents: [], agent_trace: [], context_inspector: [],
    elapsed_ms: 10, model_calls: 0, tool_calls: 0, blocked_claims: 0,
  }
  const investigation: Investigation = {
    result, runId: result.run_id, entries: [], trace: [], error: '',
  }
  const map = render(<Lab subject={era} investigation={investigation} cancel={vi.fn()} media={null} />)
  expect(screen.getByText(original)).toBeTruthy()
  expect(screen.queryByText(reason)).toBeNull()
  map.unmount()

  render(<ExpandedLab era={era} investigation={investigation} cancel={vi.fn()} onCacheCleared={vi.fn()} />)
  expect(screen.getByText(reason)).toBeTruthy()
})
