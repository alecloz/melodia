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
}
const freshRun = (): Investigation => ({ runId: '', entries: [], trace: [], result: null, error: '' })

export function useInvestigation(query: ResearchQuery | null) {
  const [snapshot, setSnapshot] = useState<{ query: ResearchQuery; investigation: Investigation } | null>(null)
  const [researchAttempt, setResearchAttempt] = useState(0)
  const research = useRef<AbortController | null>(null)

  useEffect(() => {
    if (!query) return
    const controller = new AbortController()
    research.current = controller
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
    researchStream(query, controller.signal,
      run_id => append({ run_id, event: 'research_started', status: 'running' }),
      event => append(event, event),
    ).then(result => {
      if (controller.signal.aborted) return
      append({ run_id: result.run_id, event: 'research_finished', status: result.status, elapsed_ms: result.elapsed_ms })
      update(current => ({ ...current, result }))
    }).catch(error => {
      if (controller.signal.aborted) return
      const details = error instanceof ApiError ? error.details : undefined
      if (details?.run_id) append({ run_id: details.run_id, event: 'error', status: 'failed', diagnostic_code: details.code })
      update(current => ({ ...current, error: errorText(error), diagnostic: details?.code }))
    })
    return () => controller.abort()
  }, [query, researchAttempt])

  function retryResearch() {
    research.current?.abort()
    setSnapshot(null)
    setResearchAttempt(value => value + 1)
  }

  return { investigation: snapshot && snapshot.query === query ? snapshot.investigation : freshRun(), retryResearch }
}
