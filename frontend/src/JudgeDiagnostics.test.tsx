import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'

import {
  afterEach,
  expect,
  it,
  vi,
} from 'vitest'

import type { Era, Research } from './api'
import { ExpandedLab, Lab } from './Lab'
import type { Investigation } from './useInvestigation'

afterEach(cleanup)

it.each(['fresh', 'cache'] as const)(
  'shows judge diagnostics only in AI Lab (%s)',
  origin => {
    const era: Era = {
      country_key: 'RU',
      year: 2018,
    }

    const original = 'Исходный рассказ об эпохе.'
    const reason = 'JUDGE_EDITORIAL_COMMENT'

    const result: Research = {
      ...era,
      run_id: 'judge-test',
      status: 'partial',
      verification_status: 'failed',

      narratives: [{
        role: 'historian',
        text: original,
        review_status: 'unchecked',
        review_reason: reason,
        sources: [],
        origin,
      }],

      published_claims: [],
      agents: [],
      agent_trace: [],
      context_inspector: [],
      elapsed_ms: 10,
      model_calls: 0,
      tool_calls: 0,
      blocked_claims: 0,
    }

    const investigation: Investigation = {
      result,
      runId: result.run_id,
      entries: [],
      trace: [],
      error: '',
    }

    const map = render(
      <Lab
        subject={era}
        investigation={investigation}
        cancel={vi.fn()}
        media={null}
      />,
    )

    expect(screen.getByText(original))
      .toBeTruthy()

    expect(screen.queryByText(reason))
      .toBeNull()

    map.unmount()

    render(
      <ExpandedLab
        era={era}
        investigation={investigation}
        cancel={vi.fn()}
        onCacheCleared={vi.fn()}
      />,
    )

    expect(screen.getByText(reason))
      .toBeTruthy()
  },
)

// --------------------------------------------------
// BUG-004: отображение фактических промптов моделей.
// --------------------------------------------------

const era: Era = {
  country_key: 'RU',
  year: 2018,
}

const generatorSystem =
  'Тестовый системный промпт GigaChat.'

const generatorUser =
  'Тестовый пользовательский промпт историка.'

const judgeSystem =
  'Тестовый системный промпт фактчекера.'

const judgeUser =
  'Тестовый пользовательский промпт Алисы.'

const originalNarrative =
  'Первоначальный тестовый рассказ.'

const reviewedNarrative =
  'Проверенный тестовый рассказ.'

function makeInvestigation(
  origin: 'fresh' | 'cache' = 'fresh',
  includePrompts = true,
): Investigation {
  const result: Research = {
    ...era,

    run_id: origin === 'cache'
      ? 'cache-read-run'
      : 'source-run',

    status: 'ok',
    verification_status: 'ok',

    narratives: [{
      role: 'historian',
      text: reviewedNarrative,
      review_status: 'model_reviewed',
      sources: [],
      origin,
    }],

    agents: [{
      role: 'historian',
      status: 'ok',
      model_calls: origin === 'fresh' ? 1 : 0,
      tool_calls: 0,
      origin: origin === 'fresh'
        ? 'research'
        : 'cache',
    }],

    published_claims: [],
    agent_trace: [],

    context_inspector: includePrompts
      ? [
          {
            ...era,
            role: 'historian',
            size_bytes: 100,
            selected_evidence_ids: [],
            selected_recording_ids: [],
            excluded: [],
            materials: [],

            source_run_id: 'source-run',
            diagnostic_origin: origin,

            generation_call: 1,
            generation_max_output_tokens: 2500,

            generation_messages: [
              {
                role: 'system',
                content: generatorSystem,
              },
              {
                role: 'user',
                content: generatorUser,
              },
            ],
          },
          {
            ...era,
            role: 'factchecker',
            checked_claim_role: 'historian',
            size_bytes: 120,
            selected_evidence_ids: [],
            selected_recording_ids: [],
            excluded: [],
            materials: [],

            source_run_id: 'source-run',
            diagnostic_origin: origin,

            judge_messages: [
              {
                role: 'system',
                content: judgeSystem,
              },
              {
                role: 'user',
                content: judgeUser,
              },
            ],

            original_narrative: originalNarrative,
            reviewed_narrative: reviewedNarrative,

            review_status: 'model_reviewed',
            review_model_calls: 1,
          },
        ]
      : [],

    elapsed_ms: origin === 'fresh' ? 100 : 0,
    model_calls: origin === 'fresh' ? 2 : 0,
    tool_calls: 0,
    blocked_claims: 0,
  }

  return {
    result,
    runId: result.run_id,
    entries: [],
    trace: [],
    error: '',
  }
}

function renderInspector(
  investigation: Investigation,
) {
  return render(
    <ExpandedLab
      era={era}
      investigation={investigation}
      cancel={vi.fn()}
      onCacheCleared={vi.fn()}
    />,
  )
}

it.each(['fresh', 'cache'] as const)(
  'BUG-004: displays exact model prompts only in AI Lab (%s)',
  origin => {
    const investigation = makeInvestigation(origin)

    const prompts = [
      generatorSystem,
      generatorUser,
      judgeSystem,
      judgeUser,
    ]

    const map = render(
      <Lab
        subject={era}
        investigation={investigation}
        cancel={vi.fn()}
        media={null}
      />,
    )

    for (const prompt of prompts) {
      expect(screen.queryByText(prompt))
        .toBeNull()
    }

    map.unmount()

    renderInspector(investigation)

    for (const prompt of prompts) {
      expect(
        screen.getByText(prompt, { exact: true }),
      ).toBeTruthy()
    }

    expect(screen.getAllByText('System Prompt'))
      .toHaveLength(2)

    expect(screen.getAllByText('User Prompt'))
      .toHaveLength(2)

    expect(
      screen.getAllByText('Run ID: source-run', {
        exact: true,
      }),
    ).toHaveLength(2)

    expect(
      screen.getAllByText(
        origin === 'cache' ? 'CACHE' : 'LIVE',
        { exact: true },
      ).length,
    ).toBeGreaterThanOrEqual(2)

    expect(
      screen.getByText(originalNarrative),
    ).toBeTruthy()
  },
)

it(
  'BUG-004: old cached results do not contain fabricated prompts',
  () => {
    renderInspector(
      makeInvestigation('cache', false),
    )

    expect(
      screen.getByText('Данные не сохранены'),
    ).toBeTruthy()

    expect(screen.queryByText('System Prompt'))
      .toBeNull()

    expect(screen.queryByText('User Prompt'))
      .toBeNull()

    expect(screen.queryByText(generatorSystem))
      .toBeNull()

    expect(screen.queryByText(judgeSystem))
      .toBeNull()
  },
)

it(
  'BUG-004: copies the exact prompt content',
  async () => {
    const originalDescriptor =
      Object.getOwnPropertyDescriptor(
        navigator,
        'clipboard',
      )

    const writeText = vi.fn()
      .mockResolvedValue(undefined)

    Object.defineProperty(
      navigator,
      'clipboard',
      {
        configurable: true,
        value: { writeText },
      },
    )

    try {
      renderInspector(makeInvestigation())

      const buttons = screen.getAllByText(
        'Копировать',
        { selector: 'button' },
      )

      expect(buttons).toHaveLength(4)

      fireEvent.click(buttons[0])

      await waitFor(() =>
        expect(writeText)
          .toHaveBeenCalledWith(generatorSystem),
      )

      await waitFor(() =>
        expect(
          screen.getByText('Скопировано'),
        ).toBeTruthy(),
      )

      fireEvent.click(buttons[3])

      await waitFor(() =>
        expect(writeText)
          .toHaveBeenLastCalledWith(judgeUser),
      )

      expect(writeText)
        .toHaveBeenCalledTimes(2)
    } finally {
      if (originalDescriptor) {
        Object.defineProperty(
          navigator,
          'clipboard',
          originalDescriptor,
        )
      } else {
        Reflect.deleteProperty(
          navigator,
          'clipboard',
        )
      }
    }
  },
)

it(
  'BUG-004: displays clipboard failure without false success',
  async () => {
    const originalDescriptor =
      Object.getOwnPropertyDescriptor(
        navigator,
        'clipboard',
      )

    const writeText = vi.fn()
      .mockRejectedValue(
        new Error('Clipboard unavailable'),
      )

    Object.defineProperty(
      navigator,
      'clipboard',
      {
        configurable: true,
        value: { writeText },
      },
    )

    try {
      renderInspector(makeInvestigation())

      const buttons = screen.getAllByText(
        'Копировать',
        { selector: 'button' },
      )

      fireEvent.click(buttons[0])

      await waitFor(() =>
        expect(
          screen.getByText(
            'Не удалось скопировать',
          ),
        ).toBeTruthy(),
      )

      expect(
        screen.queryByText('Скопировано'),
      ).toBeNull()

      expect(writeText)
        .toHaveBeenCalledExactlyOnceWith(
          generatorSystem,
        )
    } finally {
      if (originalDescriptor) {
        Object.defineProperty(
          navigator,
          'clipboard',
          originalDescriptor,
        )
      } else {
        Reflect.deleteProperty(
          navigator,
          'clipboard',
        )
      }
    }
  },
)