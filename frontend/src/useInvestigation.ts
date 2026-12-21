import { useEffect, useRef, useState } from 'react'
import type { Agent, Research, ResearchQuery, Trace } from './api'
import { ApiError, errorText, researchStream } from './api'

export type JournalEntry = {
  event: string
  run_id: string
  received: number
  role?: Agent
  status?: string
  elapsed_ms?: number
  diagnostic_code?: string | null
  tool?: string | null
}
export type Investigation = {
  runId: string
  entries: JournalEntry[]
  trace: Trace[]
  result: Research | null
  error: string
  diagnostic?: string
  waiting?: 'retrying' | 'manual'
  cancelled?: boolean
}
const freshRun = (): Investigation => ({ runId: '', entries: [], trace: [], result: null, error: '' })
const retryDelays = [2000, 4000, 8000]

export function useInvestigation(query: ResearchQuery | null) {
  const [snapshot, setSnapshot] = useState<{ query: ResearchQuery; investigation: Investigation } | null>(null)
  const [researchAttempt, setResearchAttempt] = useState(0)
  const research = useRef<{ controller: AbortController; settled: boolean; interrupt: () => void } | null>(null)
  const completed = useRef<{ query: ResearchQuery; attempt: number } | null>(null)

  useEffect(() => {
    if (!query) return
    if (completed.current?.query === query && completed.current.attempt === researchAttempt) return
    const controller = new AbortController()
    const run = { controller, settled: false, interrupt }
    research.current = run
    let timer: number | undefined
    setSnapshot({ query, investigation: freshRun() })
    const update = (apply: (current: Investigation) => Investigation) => {
      setSnapshot(current => current?.query === query && !controller.signal.aborted
        ? { query, investigation: apply(current.investigation) } : current)
    }
    const append = (entry: Omit<JournalEntry, 'received'>, trace?: Trace) => {
      if (controller.signal.aborted) return
      const received = Date.now()
      update(current => ({
        ...current,
        runId: entry.run_id || current.runId,
        entries: [...current.entries, { ...entry, received }],
        trace: trace ? [...current.trace, trace] : current.trace,
      }))
    }
    async function start(target: ResearchQuery, retry = 0) {
      if (controller.signal.aborted) return
      try {
        const result = await researchStream(target, controller.signal,
          run_id => {
            update(current => ({ ...current, waiting: undefined, diagnostic: undefined }))
            append({ run_id, event: 'research_started', status: 'running' })
          },
          event => append(event, event),
        )
        if (controller.signal.aborted) return
        run.settled = true
        completed.current = { query: target, attempt: researchAttempt }
        append({ run_id: result.run_id, event: 'research_finished', status: result.status, elapsed_ms: result.elapsed_ms })
        update(current => ({ ...current, result, waiting: undefined }))
      } catch (error) {
        if (controller.signal.aborted) return
        const details = error instanceof ApiError ? error.details : undefined
        if (error instanceof ApiError && details?.status === 429 &&
            (details.code === 'RESEARCH_LIMIT' || details.code === 'RESEARCH_IN_PROGRESS') && !details.run_id) {
          const delay = retryDelays[retry]
          run.settled = delay === undefined
          const waiting = run.settled ? 'manual' : 'retrying'
          update(current => ({ ...current, waiting, diagnostic: details.code }))
          if (delay !== undefined) timer = window.setTimeout(
            () => void start(target, retry + 1), Math.max(delay, error.retryAfterMs),
          )
          return
        }
        run.settled = true
        if (details?.run_id) append({ run_id: details.run_id, event: 'error', status: 'failed', diagnostic_code: details.code })
        update(current => ({ ...current, waiting: undefined, error: errorText(error), diagnostic: details?.code }))
      }
    }

    function interrupt() {
      if (!run.settled) controller.abort()
      window.clearTimeout(timer)
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted && controller.signal.aborted && !run.settled) setResearchAttempt(value => value + 1)
    }
    window.addEventListener('pagehide', interrupt)
    window.addEventListener('pageshow', restore)
    void start(query)
    return () => {
      window.removeEventListener('pagehide', interrupt)
      window.removeEventListener('pageshow', restore)
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [query, researchAttempt])

  function retryResearch() {
    const run = research.current
    if (!run?.settled) return
    run.settled = false
    run.controller.abort()
    setSnapshot(null)
    setResearchAttempt(value => value + 1)
  }

  function cancelResearch() {
    const run = research.current
    if (!run || run.settled) return
    run.interrupt()
    run.settled = true
    setSnapshot(current => {
      if (!current || current.query !== query) return current
      const { investigation } = current
      return { query, investigation: {
        ...investigation, waiting: undefined, cancelled: true,
        entries: [...investigation.entries, {
          event: 'research_cancelled', status: 'cancelled', run_id: investigation.runId, received: Date.now(),
        }],
      } }
    })
  }

  return { investigation: snapshot && snapshot.query === query ? snapshot.investigation : freshRun(), retryResearch, cancelResearch }
}
