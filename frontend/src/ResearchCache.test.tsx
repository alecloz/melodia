import { useState } from 'react'
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react'

import {
  afterEach,
  beforeEach,
  expect,
  it,
  vi,
} from 'vitest'

import {
  getResearchContext,
  researchStream,
} from './api'

import type {
  EraResearch,
  Research,
} from './api'

import { ExpandedLab } from './Lab'
import { useInvestigation } from './useInvestigation'

vi.mock('./api', async importOriginal => ({
  ...await importOriginal<typeof import('./api')>(),
  researchStream: vi.fn(),
  getResearchContext: vi.fn(),
}))

const first: EraResearch = {
  country_key: 'RU',
  year: 1988,
  recording_id: 'song-a',
}

const second: EraResearch = {
  ...first,
  recording_id: 'song-b',
}

const other: EraResearch = {
  ...first,
  year: 1989,
}

const deleteCache = vi.fn()

const clearEra = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Очистить кэш выбранной эпохи',
    }),
  )

const clearAll = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Очистить весь мой кэш',
    }),
  )

const start = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Запустить тестовое исследование',
    }),
  )

const selectFirst = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Трек A',
    }),
  )

const selectSecond = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Трек B',
    }),
  )

const selectOther = () =>
  fireEvent.click(
    screen.getByRole('button', {
      name: 'Другая эпоха',
    }),
  )

const result = () =>
  screen.getByTestId('result').textContent

const loading = () =>
  screen.getByTestId('loading-context').textContent

const deleted = (count: number) =>
  new Response(JSON.stringify({ deleted: count }))

function cachedResult(
  query: EraResearch,
  state: 'hit' | 'partial' | 'miss' = 'hit',
  runId = 'cached-run',
): Research {
  const hasResults = state !== 'miss'

  return {
    ...query,

    run_id: runId,

    status:
      state === 'miss'
        ? 'empty'
        : state === 'partial'
          ? 'partial'
          : 'ok',

    verification_status:
      hasResults ? 'ok' : 'empty',

    published_claims: [],

    narratives: hasResults
      ? [
          {
            role: 'historian',
            text: 'Сохранённый тестовый рассказ эпохи.',
            review_status: 'model_reviewed',
            sources: [],
            origin: 'cache',
          },

          ...(state === 'hit' && query.recording_id
            ? [
                {
                  role: 'musicologist' as const,
                  text: 'Сохранённый тестовый рассказ о композиции.',
                  review_status: 'model_reviewed' as const,
                  recording_id: query.recording_id,
                  sources: [],
                  origin: 'cache' as const,
                },
              ]
            : []),
        ]
      : [],

    agents: [],
    agent_trace: [],
    context_inspector: [],

    model_calls: 0,
    tool_calls: 0,
    blocked_claims: 0,
    elapsed_ms: 0,

    context_cache: {
      epoch: state,

      music: query.recording_id
        ? state === 'hit'
          ? 'hit'
          : 'miss'
        : 'not_requested',

      avoided_agents: hasResults ? 1 : 0,

      planned_roles: [],

      ready_roles:
        hasResults ? ['historian'] : [],

      snapshot_only: true,
    },
  }
}

function Harness({
  session = 0,
}: {
  session?: number
}) {
  const [query, setQuery] = useState(first)

  const {
    investigation,
    requestResearch,
    resetCache,
    cancelResearch,
  } = useInvestigation(query, {
    reuse: true,
    session,
  })

  return <>
    <button onClick={requestResearch}>
      Запустить тестовое исследование
    </button>

    <button onClick={() => setQuery(first)}>
      Трек A
    </button>

    <button onClick={() => setQuery(second)}>
      Трек B
    </button>

    <button onClick={() => setQuery(other)}>
      Другая эпоха
    </button>

    <output data-testid="result">
      {investigation.result?.run_id ?? 'пусто'}
    </output>

    <output data-testid="loading-context">
      {investigation.loadingContext
        ? 'loading'
        : 'idle'}
    </output>

    <output data-testid="narratives">
      {investigation.result?.narratives?.length ?? 0}
    </output>

    <output data-testid="cache-state">
      {investigation.result?.context_cache?.epoch ?? 'none'}
    </output>

    <ExpandedLab
      investigation={investigation}
      era={query}
      cancel={cancelResearch}
      onCacheCleared={resetCache}
    />
  </>
}

beforeEach(() => {
  vi.resetAllMocks()

  vi.stubGlobal('fetch', deleteCache)

  vi.spyOn(window, 'confirm')
    .mockReturnValue(true)

  vi.mocked(getResearchContext)
    .mockImplementation(async query =>
      cachedResult(query, 'miss'),
    )

  let run = 0

  vi.mocked(researchStream)
    .mockImplementation(
      async (query, _signal, onStart) => {
        if ('work_id' in query) {
          throw new Error('Expected an era')
        }

        const run_id = `run-${++run}`

        onStart(run_id)

        return {
          ...query,
          run_id,
          status: 'ok',
          verification_status: 'ok',
          published_claims: [],
          agents: [],
          agent_trace: [],
          context_inspector: [],
          model_calls: 0,
          tool_calls: 0,
          blocked_claims: 0,
          elapsed_ms: 0,
        }
      },
    )
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

// -----------------------------------------------------
// Существующие регрессионные тесты очистки кэша.
// -----------------------------------------------------

it.each([
  [
    'эпохи',
    clearEra,
    '/api/research/cache?country_key=RU&year=1988',
    3,
  ],
  [
    'всего кэша',
    clearAll,
    '/api/research/cache',
    0,
  ],
] as const)(
  'после очистки %s сбрасывает текущий результат и кэш обоих треков',
  async (_, clear, path, count) => {
    deleteCache.mockResolvedValueOnce(
      deleted(count),
    )

    render(<Harness />)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    selectSecond()

    await waitFor(() =>
      expect(result()).toBe('run-2'),
    )

    selectFirst()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    clear()

    await waitFor(() =>
      expect(result()).toBe('пусто'),
    )

    expect(deleteCache).toHaveBeenCalledOnce()

    expect(deleteCache).toHaveBeenCalledWith(
      path,
      expect.objectContaining({
        method: 'DELETE',
      }),
    )

    selectSecond()

    expect(result()).toBe('пусто')

    expect(researchStream)
      .toHaveBeenCalledTimes(2)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-3'),
    )
  },
)

it(
  'после очистки другой эпохи сохраняет текущий результат',
  async () => {
    deleteCache.mockResolvedValueOnce(
      deleted(1),
    )

    render(<Harness />)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    fireEvent.change(
      screen.getByLabelText('Год для очистки кэша'),
      {
        target: {
          value: '1989',
        },
      },
    )

    clearEra()

    await screen.findByText(
      'Кэш очищен. Удалено записей: 1.',
    )

    expect(result()).toBe('run-1')
  },
)

it(
  'при HTTP 409 сохраняет текущий результат',
  async () => {
    deleteCache.mockResolvedValueOnce(
      new Response('{}', {
        status: 409,
      }),
    )

    render(<Harness />)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    clearAll()

    await screen.findByText(
      'Дождитесь завершения активного исследования.',
    )

    expect(result()).toBe('run-1')
  },
)

it(
  'при смене эпохи до ответа сохраняет результаты новой эпохи',
  async () => {
    let respond!: (response: Response) => void

    deleteCache.mockImplementationOnce(
      () =>
        new Promise<Response>(resolve => {
          respond = resolve
        }),
    )

    render(<Harness />)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    clearEra()

    selectOther()

    start()

    await waitFor(() =>
      expect(result()).toBe('run-2'),
    )

    await act(async () => {
      respond(deleted(1))
    })

    expect(result()).toBe('run-2')
  },
)

it(
  'сбрасывает выбранную для очистки эпоху, если она открыта к моменту ответа',
  async () => {
    let respond!: (response: Response) => void

    deleteCache.mockImplementationOnce(
      () =>
        new Promise<Response>(resolve => {
          respond = resolve
        }),
    )

    render(<Harness />)

    await waitFor(() =>
      expect(loading()).toBe('idle'),
    )

    fireEvent.change(
      screen.getByLabelText('Год для очистки кэша'),
      {
        target: {
          value: '1989',
        },
      },
    )

    clearEra()

    selectOther()

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    await act(async () => {
      respond(deleted(1))
    })

    await waitFor(() =>
      expect(result()).toBe('пусто'),
    )
  },
)

// -----------------------------------------------------
// BUG-003: восстановление сохранённых исследований.
// -----------------------------------------------------

it(
  'BUG-003: автоматически восстанавливает исследование после повторного монтирования без нового запуска LLM',
  async () => {
    const initial = render(<Harness />)

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    initial.unmount()

    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(
        cachedResult(
          first,
          'hit',
          'restored-run',
        ),
      )

    render(<Harness />)

    await waitFor(() =>
      expect(result()).toBe('restored-run'),
    )

    expect(getResearchContext)
      .toHaveBeenLastCalledWith(
        first,
        expect.any(AbortSignal),
      )

    expect(researchStream)
      .toHaveBeenCalledTimes(1)

    expect(loading()).toBe('idle')

    expect(
      screen.getByTestId('narratives').textContent,
    ).toBe('2')
  },
)

it(
  'BUG-003: при отсутствии кэша ожидает ручного запуска',
  async () => {
    render(<Harness />)

    await waitFor(() => {
      expect(getResearchContext)
        .toHaveBeenCalledOnce()

      expect(loading()).toBe('idle')
    })

    expect(result()).toBe('пусто')

    expect(researchStream)
      .not.toHaveBeenCalled()

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    expect(researchStream)
      .toHaveBeenCalledOnce()
  },
)

it(
  'BUG-003: восстанавливает частичный результат без автоматического вызова LLM',
  async () => {
    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(
        cachedResult(
          first,
          'partial',
          'partial-run',
        ),
      )

    render(<Harness />)

    await waitFor(() =>
      expect(result()).toBe('partial-run'),
    )

    expect(
      screen.getByTestId('cache-state').textContent,
    ).toBe('partial')

    expect(
      screen.getByTestId('narratives').textContent,
    ).toBe('1')

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)

it(
  'BUG-003: восстанавливает другую эпоху и игнорирует запоздавший ответ предыдущей эпохи',
  async () => {
    let respond!: (value: Research) => void

    vi.mocked(getResearchContext)
      .mockImplementationOnce(
        () =>
          new Promise<Research>(resolve => {
            respond = resolve
          }),
      )

      .mockResolvedValueOnce(
        cachedResult(
          other,
          'hit',
          'other-era',
        ),
      )

    render(<Harness />)

    await waitFor(() =>
      expect(getResearchContext)
        .toHaveBeenCalledOnce(),
    )

    const signal =
      vi.mocked(getResearchContext)
        .mock.calls[0][1]

    expect(loading()).toBe('loading')

    selectOther()

    await waitFor(() =>
      expect(result()).toBe('other-era'),
    )

    expect(signal.aborted).toBe(true)

    await act(async () => {
      respond(
        cachedResult(
          first,
          'hit',
          'stale-era',
        ),
      )
    })

    expect(result()).toBe('other-era')

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)

it(
  'BUG-003: после смены пользовательской сессии не показывает старое исследование',
  async () => {
    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(
        cachedResult(
          first,
          'hit',
          'user-one',
        ),
      )

    const view = render(
      <Harness session={1} />,
    )

    await waitFor(() =>
      expect(result()).toBe('user-one'),
    )

    view.rerender(
      <Harness session={2} />,
    )

    await waitFor(() => {
      expect(result()).toBe('пусто')
      expect(loading()).toBe('idle')
    })

    expect(getResearchContext)
      .toHaveBeenCalledTimes(2)

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)

it(
  'BUG-003: при недоступности API кэша сохраняет ручной запуск исследования',
  async () => {
    vi.mocked(getResearchContext)
      .mockRejectedValueOnce(
        new Error('Cache unavailable'),
      )

    render(<Harness />)

    await waitFor(() => {
      expect(getResearchContext)
        .toHaveBeenCalledOnce()

      expect(loading()).toBe('idle')
    })

    expect(result()).toBe('пусто')

    expect(researchStream)
      .not.toHaveBeenCalled()

    start()

    await waitFor(() =>
      expect(result()).toBe('run-1'),
    )

    expect(researchStream)
      .toHaveBeenCalledOnce()
  },
)

it(
  'BUG-003: после удаления сохранённый результат не восстанавливается',
  async () => {
    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(
        cachedResult(
          first,
          'hit',
          'before-delete',
        ),
      )

    deleteCache.mockResolvedValueOnce(
      deleted(2),
    )

    const view = render(<Harness />)

    await waitFor(() =>
      expect(result()).toBe('before-delete'),
    )

    clearAll()

    await waitFor(() => {
      expect(result()).toBe('пусто')
      expect(loading()).toBe('idle')
    })

    view.unmount()

    render(<Harness />)

    await waitFor(() =>
      expect(loading()).toBe('idle'),
    )

    expect(result()).toBe('пусто')

    expect(deleteCache)
      .toHaveBeenCalledOnce()

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)

it(
  'BUG-003: после восстановления эпохи загружает сохранённую композицию без автоматического вызова LLM',
  async () => {
    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(
        cachedResult(
          first,
          'hit',
          'cached-song-a',
        ),
      )

      .mockResolvedValueOnce(
        cachedResult(
          second,
          'hit',
          'cached-song-b',
        ),
      )

    render(<Harness />)

    await waitFor(() =>
      expect(result()).toBe('cached-song-a'),
    )

    selectSecond()

    await waitFor(() =>
      expect(result()).toBe('cached-song-b'),
    )

    expect(getResearchContext)
      .toHaveBeenLastCalledWith(
        second,
        expect.any(AbortSignal),
      )

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)

it(
  'BUG-003: отклоняет ответ кэша с признаками нового вызова модели',
  async () => {
    const invalid = {
      ...cachedResult(
        first,
        'hit',
        'invalid-cache',
      ),

      model_calls: 1,
    }

    vi.mocked(getResearchContext)
      .mockResolvedValueOnce(invalid)

    render(<Harness />)

    await waitFor(() => {
      expect(getResearchContext)
        .toHaveBeenCalledOnce()

      expect(loading()).toBe('idle')
    })

    expect(result()).toBe('пусто')

    expect(researchStream)
      .not.toHaveBeenCalled()
  },
)