import { useState } from 'react'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { researchStream } from './api'
import type { EraResearch } from './api'
import { ExpandedLab } from './Lab'
import { useInvestigation } from './useInvestigation'

vi.mock('./api', async importOriginal => ({
  ...await importOriginal<typeof import('./api')>(),
  researchStream: vi.fn(),
}))

const first: EraResearch = { country_key: 'RU', year: 1988, recording_id: 'song-a' }
const second: EraResearch = { ...first, recording_id: 'song-b' }
const other: EraResearch = { ...first, year: 1989 }
const deleteCache = vi.fn()
const clearEra = () => fireEvent.click(screen.getByRole('button', { name: 'Очистить кэш выбранной эпохи' }))
const clearAll = () => fireEvent.click(screen.getByRole('button', { name: 'Очистить весь мой кэш' }))
const start = () => fireEvent.click(screen.getByRole('button', { name: 'Запустить тестовое исследование' }))
const result = () => screen.getByTestId('result').textContent
const deleted = (count: number) => new Response(JSON.stringify({ deleted: count }))

function Harness() {
  const [query, setQuery] = useState(first)
  const { investigation, requestResearch, resetCache, cancelResearch } = useInvestigation(query, { reuse: true })
  return <>
    <button onClick={requestResearch}>Запустить тестовое исследование</button>
    <button onClick={() => setQuery(first)}>Трек A</button>
    <button onClick={() => setQuery(second)}>Трек B</button>
    <button onClick={() => setQuery(other)}>Другая эпоха</button>
    <output data-testid="result">{investigation.result?.run_id ?? 'пусто'}</output>
    <ExpandedLab investigation={investigation} era={query} cancel={cancelResearch} onCacheCleared={resetCache} />
  </>
}

beforeEach(() => {
  vi.resetAllMocks()
  vi.stubGlobal('fetch', deleteCache)
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  let run = 0
  vi.mocked(researchStream).mockImplementation(async (query, _signal, onStart) => {
    if ('work_id' in query) throw new Error('Expected an era')
    const run_id = `run-${++run}`
    onStart(run_id)
    return {
      ...query, run_id, status: 'ok', verification_status: 'ok',
      published_claims: [], agents: [], agent_trace: [], context_inspector: [],
      model_calls: 0, tool_calls: 0, blocked_claims: 0, elapsed_ms: 0,
    }
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

it.each([
  ['эпохи', clearEra, '/api/research/cache?country_key=RU&year=1988', 3],
  ['всего кэша', clearAll, '/api/research/cache', 0],
] as const)('после очистки %s сбрасывает текущий результат и кэш обоих треков', async (_, clear, path, count) => {
  deleteCache.mockResolvedValueOnce(deleted(count))
  render(<Harness />)
  start()
  await waitFor(() => expect(result()).toBe('run-1'))
  fireEvent.click(screen.getByRole('button', { name: 'Трек B' }))
  await waitFor(() => expect(result()).toBe('run-2'))
  fireEvent.click(screen.getByRole('button', { name: 'Трек A' }))
  await waitFor(() => expect(result()).toBe('run-1'))

  clear()
  await waitFor(() => expect(result()).toBe('пусто'))
  expect(deleteCache).toHaveBeenCalledOnce()
  expect(deleteCache).toHaveBeenCalledWith(path, expect.objectContaining({ method: 'DELETE' }))
  fireEvent.click(screen.getByRole('button', { name: 'Трек B' }))
  expect(result()).toBe('пусто')
  expect(researchStream).toHaveBeenCalledTimes(2)
  start()
  await waitFor(() => expect(result()).toBe('run-3'))
})

it('после очистки другой эпохи сохраняет текущий результат', async () => {
  deleteCache.mockResolvedValueOnce(deleted(1))
  render(<Harness />)
  start()
  await waitFor(() => expect(result()).toBe('run-1'))
  fireEvent.change(screen.getByLabelText('Год для очистки кэша'), { target: { value: '1989' } })
  clearEra()
  await screen.findByText('Кэш очищен. Удалено записей: 1.')
  expect(result()).toBe('run-1')
})

it('при HTTP 409 сохраняет текущий результат', async () => {
  deleteCache.mockResolvedValueOnce(new Response('{}', { status: 409 }))
  render(<Harness />)
  start()
  await waitFor(() => expect(result()).toBe('run-1'))
  clearAll()
  await screen.findByText('Дождитесь завершения активного исследования.')
  expect(result()).toBe('run-1')
})

it('при смене эпохи до ответа сохраняет результаты новой эпохи', async () => {
  let respond!: (response: Response) => void
  deleteCache.mockImplementationOnce(() => new Promise<Response>(resolve => { respond = resolve }))
  render(<Harness />)
  start()
  await waitFor(() => expect(result()).toBe('run-1'))
  clearEra()
  fireEvent.click(screen.getByRole('button', { name: 'Другая эпоха' }))
  start()
  await waitFor(() => expect(result()).toBe('run-2'))

  await act(async () => respond(deleted(1)))
  expect(result()).toBe('run-2')
})

it('сбрасывает выбранную для очистки эпоху, если она открыта к моменту ответа', async () => {
  let respond!: (response: Response) => void
  deleteCache.mockImplementationOnce(() => new Promise<Response>(resolve => { respond = resolve }))
  render(<Harness />)
  fireEvent.change(screen.getByLabelText('Год для очистки кэша'), { target: { value: '1989' } })
  clearEra()
  fireEvent.click(screen.getByRole('button', { name: 'Другая эпоха' }))
  start()
  await waitFor(() => expect(result()).toBe('run-1'))

  await act(async () => respond(deleted(1)))
  expect(result()).toBe('пусто')
})
