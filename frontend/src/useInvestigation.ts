import { useEffect, useRef, useState } from 'react'
import type { Research, ResearchQuery, ResearchTiming, Trace } from './api'
import { ApiError, errorText, getResearchContext, researchStream } from './api'

export type JournalEntry = {
  event: string
  run_id: string
  received: number
  role?: Trace['role']
  cache_scope?: Trace['cache_scope']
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
  running?: boolean
  loadingContext?: boolean
  timing?: ResearchTiming
  slotWaitMs?: number
  cancelledRuns?: number
}

const freshRun = (): Investigation => ({
  runId: '',
  entries: [],
  trace: [],
  result: null,
  error: '',
})

const retryDelays = [2000, 4000, 8000]

type Snapshot = {
  query: ResearchQuery
  session: number
  investigation: Investigation
}

type Intent = {
  query: ResearchQuery
  session: number
}

function epochPreview(
  snapshot: Snapshot | null,
  query: ResearchQuery | null,
  session: number,
): Research | null {
  const result = snapshot?.investigation.result

  if (
    !snapshot ||
    !result ||
    snapshot.session !== session ||
    !query ||
    'work_id' in query ||
    result.country_key !== query.country_key ||
    result.year !== query.year
  ) return null

  const claims = result.published_claims
    .filter(claim =>
      claim.role !== 'musicologist' && !claim.recording_id
    )
    .map(claim => ({
      ...claim,
      origin: 'cache' as const,
    }))

  const narratives = (result.narratives ?? [])
    .filter(item =>
      item.role !== 'musicologist' && !item.recording_id
    )
    .map(item => ({
      ...item,
      origin: 'cache' as const,
    }))

  const ids = new Set(
    claims.map(claim => claim.claim_id),
  )

  const verifiedRoles = new Set([
    ...claims.map(claim => claim.role),
    ...narratives.map(item => item.role),
  ])

  const citedEvidence = new Set([
    ...claims.flatMap(claim =>
      claim.sources.map(source => source.evidence_id)
    ),
    ...narratives.flatMap(item =>
      item.sources.map(source => source.evidence_id)
    ),
  ])

  const factchecks = result.factchecks?.filter(
    check =>
      check.published_claim_id &&
      ids.has(check.published_claim_id),
  )

  return {
    ...result,

    status:
      claims.length || narratives.length
        ? 'partial'
        : 'empty',

    recording_id: query.recording_id,
    recordings: [],
    published_claims: claims,
    narratives,

    agents: result.agents
      .filter(agent => verifiedRoles.has(agent.role))
      .map(agent => ({
        ...agent,
        model_calls: 0,
        tool_calls: 0,
        origin: 'cache',
      })),

    factchecks,

    context_inspector: result.context_inspector
      .filter(context =>
        context.role !== 'factchecker' &&
        verifiedRoles.has(context.role)
      )
      .map(context => ({
        ...context,
        excluded: [],
        selected_recording_ids: [],
        recordings: [],

        selected_evidence_ids:
          context.selected_evidence_ids.filter(
            id => citedEvidence.has(id),
          ),

        materials: context.materials?.filter(
          material => citedEvidence.has(material.evidence_id),
        ),
      })),

    agent_trace: [],
    model_calls: 0,
    tool_calls: 0,
    token_usage: null,
    blocked_claims: 0,
    formed_claims: claims.length,

    verified_claims: claims.filter(
      claim => claim.publication_status === 'verified',
    ).length,

    source_linked_claims: claims.filter(
      claim => claim.publication_status === 'source_linked',
    ).length,

    technical_errors: factchecks?.filter(
      check => check.status !== 'ok',
    ).length,

    contradicted_claims: 0,
    insufficient_claims: 0,

    unavailable_sources: result.unavailable_sources?.filter(
      role => role !== 'musicologist',
    ),

    elapsed_ms: 0,
    timing: null,

    context_cache: result.context_cache
      ? {
          ...result.context_cache,
          music: query.recording_id
            ? 'miss'
            : 'not_requested',

          snapshot_only: true,
          planned_roles: [],

          ready_roles:
            result.context_cache.ready_roles.filter(
              role => role !== 'musicologist',
            ),
        }
      : undefined,
  }
}

export function useInvestigation(
  query: ResearchQuery | null,
  {
    reuse = false,
    session = 0,
  }: {
    reuse?: boolean
    session?: number
  } = {},
) {
  const [snapshot, setSnapshot] =
    useState<Snapshot | null>(null)

  const requested = useRef<Intent | null>(null)
  const activeEpoch = useRef('')
  const researchedEpoch = useRef(false)

  const songResults = useRef(
    new Map<string, Investigation>(),
  )

  const previousSong = useRef('')
  const cancelledRuns = useRef(0)

  const [researchAttempt, setResearchAttempt] =
    useState(0)

  const research = useRef<{
    controller: AbortController
    settled: boolean
    interrupt: () => void
  } | null>(null)

  useEffect(() => {
    if (!query) {
      activeEpoch.current = ''
      researchedEpoch.current = false
      previousSong.current = ''
      songResults.current.clear()
      requested.current = null
      setSnapshot(null)
      return
    }

    const intent =
      requested.current?.query === query &&
      requested.current.session === session
        ? requested.current
        : null

    requested.current = null

    const epochKey = 'work_id' in query
      ? `${session}:work:${query.work_id}`
      : `${session}:${query.country_key}:${query.year}`

    if (activeEpoch.current !== epochKey) {
      activeEpoch.current = epochKey
      researchedEpoch.current = false
      previousSong.current = ''
      songResults.current.clear()
    }

    const songId = 'work_id' in query
      ? ''
      : query.recording_id ?? ''

    const songChanged =
      previousSong.current !== songId

    previousSong.current = songId

    const savedSong =
      songResults.current.get(songId)

    const autoMusic =
      reuse &&
      researchedEpoch.current &&
      songChanged &&
      !!songId &&
      !savedSong

    if (intent) {
      researchedEpoch.current = true
    }

    const shouldRun = !!intent || autoMusic

    // Чтение сохранённого результата не является
    // новым исследованием и не вызывает LLM.
    const shouldRestore =
      reuse &&
      !('work_id' in query) &&
      !shouldRun &&
      !savedSong

    const controller = new AbortController()

    const run = {
      controller,
      settled: !shouldRun,
      interrupt,
    }

    research.current = run

    let timer: number | undefined
    let waitStarted: number | undefined

    setSnapshot(current => ({
      query,
      session,

      investigation: {
        ...(savedSong && !shouldRun
          ? savedSong
          : freshRun()),

        result:
          savedSong?.result ??
          (
            reuse && researchedEpoch.current
              ? epochPreview(current, query, session)
              : null
          ),

        loadingContext:
          shouldRestore || (reuse && shouldRun),

        running: shouldRun,
      },
    }))

    const update = (
      apply: (current: Investigation) => Investigation,
    ) => {
      setSnapshot(current =>
        current?.query === query &&
        current.session === session &&
        !controller.signal.aborted
          ? {
              query,
              session,
              investigation: apply(current.investigation),
            }
          : current,
      )
    }

    const append = (
      entry: Omit<JournalEntry, 'received'>,
      trace?: Trace,
    ) => {
      if (controller.signal.aborted) return

      const received = Date.now()

      update(current => ({
        ...current,

        runId:
          entry.cache_scope
            ? current.runId
            : entry.run_id || current.runId,

        entries: [
          ...current.entries,
          { ...entry, received },
        ],

        trace: trace
          ? [...current.trace, trace]
          : current.trace,
      }))
    }

    // Восстанавливаем результаты только через
    // существующий API чтения серверного кэша.
    async function restoreCachedResult(
      selection: ResearchQuery,
    ) {
      if (
        'work_id' in selection ||
        controller.signal.aborted
      ) return

      try {
        const result = await getResearchContext(
          {
            country_key: selection.country_key,
            year: selection.year,
            recording_id: selection.recording_id,
          },
          controller.signal,
        )

        if (controller.signal.aborted) return

        if (
          !result.context_cache?.snapshot_only ||
          result.model_calls !== 0 ||
          result.tool_calls !== 0
        ) {
          throw new Error(
            'Invalid cached research response',
          )
        }

        const hasSavedResults =
          result.published_claims.length > 0 ||
          (result.narratives?.length ?? 0) > 0

        update(current => ({
          ...current,

          runId: hasSavedResults
            ? result.run_id
            : '',

          result: hasSavedResults
            ? result
            : null,

          trace: hasSavedResults
            ? result.agent_trace
            : [],

          error: '',
          diagnostic: undefined,
          waiting: undefined,
          running: false,
          loadingContext: false,
        }))
      } catch {
        if (controller.signal.aborted) return

        // Недоступность API чтения кэша не должна
        // автоматически запускать платное исследование.
        // Пользователь сохраняет возможность ручного запуска.
        update(current => ({
          ...current,
          running: false,
          loadingContext: false,
        }))
      }
    }

    async function start(
      target: ResearchQuery,
      retry = 0,
    ) {
      if (controller.signal.aborted) return

      try {
        const result = await researchStream(
          target,
          controller.signal,

          run_id => {
            update(current => ({
              ...current,
              waiting: undefined,
              diagnostic: undefined,
              running: true,

              slotWaitMs:
                waitStarted === undefined
                  ? 0
                  : Math.round(
                      performance.now() - waitStarted,
                    ),
            }))

            append({
              run_id,
              event: 'research_started',
              status: 'running',
            })
          },

          event => append(event, event),
        )

        if (controller.signal.aborted) return

        run.settled = true

        append({
          run_id: result.run_id,
          event: 'research_finished',
          status: result.status,
          elapsed_ms: result.elapsed_ms,
        })

        update(current => ({
          ...current,
          result,
          waiting: undefined,
          running: false,
          loadingContext: false,
        }))
      } catch (error) {
        if (controller.signal.aborted) return

        const details = error instanceof ApiError
          ? error.details
          : undefined

        if (
          error instanceof ApiError &&
          details?.status === 429 &&
          (
            details.code === 'RESEARCH_LIMIT' ||
            details.code === 'RESEARCH_IN_PROGRESS'
          ) &&
          !details.run_id
        ) {
          const delay = retryDelays[retry]

          waitStarted ??= performance.now()

          run.settled = delay === undefined

          const waiting = run.settled
            ? 'manual'
            : 'retrying'

          update(current => ({
            ...current,
            waiting,
            diagnostic: details.code,
            running: false,

            slotWaitMs: Math.round(
              performance.now() - waitStarted!,
            ),
          }))

          if (delay !== undefined) {
            timer = window.setTimeout(
              () => void start(target, retry + 1),
              Math.max(delay, error.retryAfterMs),
            )
          }

          return
        }

        run.settled = true

        if (details?.run_id) {
          append({
            run_id: details.run_id,
            event: 'error',
            status: 'failed',
            diagnostic_code: details.code,
          })
        }

        update(current => ({
          ...current,
          waiting: undefined,
          running: false,
          error: errorText(error),
          diagnostic: details?.code,

          timing: error instanceof ApiError
            ? error.timing
            : undefined,
        }))
      }
    }

    function interrupt() {
      if (!controller.signal.aborted) {
        if (!run.settled) {
          cancelledRuns.current++
        }

        controller.abort()
      }

      window.clearTimeout(timer)
    }

    function restore(event: PageTransitionEvent) {
      if (event.persisted) {
        // После восстановления страницы из BFCache
        // перечитываем актуальные серверные данные.
        activeEpoch.current = ''
        researchedEpoch.current = false
        previousSong.current = ''
        songResults.current.clear()
        requested.current = null

        setSnapshot(null)

        setResearchAttempt(value => value + 1)
      }
    }

    async function prepare(
      selection: ResearchQuery,
    ) {
      if (!reuse || 'work_id' in selection) {
        if (intent) {
          await start(selection)
        }

        return
      }

      if (!shouldRun) {
        run.settled = true

        if (shouldRestore) {
          await restoreCachedResult(selection)
        }

        return
      }

      if (
        autoMusic &&
        !('work_id' in selection)
      ) {
        update(current => ({
          ...current,
          loadingContext: false,
          running: true,
        }))

        await start({
          ...selection,
          part: 'music',
        })

        return
      }

      update(current => ({
        ...current,
        loadingContext: false,
        running: true,
      }))

      await start(selection)
    }

    window.addEventListener(
      'pagehide',
      interrupt,
    )

    window.addEventListener(
      'pageshow',
      restore,
    )

    void prepare(query)

    return () => {
      window.removeEventListener(
        'pagehide',
        interrupt,
      )

      window.removeEventListener(
        'pageshow',
        restore,
      )

      interrupt()
      controller.abort()
    }
  }, [query, researchAttempt, reuse, session])

  useEffect(() => {
    if (
      !reuse ||
      !snapshot ||
      snapshot.query !== query ||
      snapshot.session !== session ||
      !query ||
      'work_id' in query
    ) return

    const state = snapshot.investigation

    if (
      query.recording_id &&
      state.result &&
      !state.running &&
      !state.loadingContext &&
      !state.waiting &&
      !state.cancelled &&
      !state.error &&
      state.entries.some(
        entry => entry.event === 'research_finished',
      )
    ) {
      songResults.current.set(
        query.recording_id,
        state,
      )
    }
  }, [snapshot, query, reuse, session])

  function resetCache(
    era?: {
      country_key: string
      year: number
    },
  ) {
    // DELETE может завершиться после переключения
    // эпохи или пользовательской сессии.
    const epoch = activeEpoch.current

    if (
      epoch &&
      !epoch.startsWith(`${session}:`)
    ) return

    if (
      era &&
      epoch !== `${session}:${era.country_key}:${era.year}`
    ) return

    research.current?.interrupt()
    research.current?.controller.abort()

    research.current = null
    requested.current = null
    activeEpoch.current = ''
    researchedEpoch.current = false
    previousSong.current = ''

    songResults.current.clear()

    setSnapshot(null)

    setResearchAttempt(value => value + 1)
  }

  function requestResearch() {
    if (
      !query ||
      requested.current ||
      research.current?.settled === false
    ) return

    requested.current = {
      query,
      session,
    }

    setResearchAttempt(value => value + 1)
  }

  function cancelResearch() {
    const run = research.current

    if (!run || run.settled) return

    run.interrupt()
    run.settled = true

    setSnapshot(current => {
      if (
        !current ||
        current.query !== query ||
        current.session !== session
      ) return current

      const { investigation } = current

      return {
        query,
        session,

        investigation: {
          ...investigation,
          waiting: undefined,
          cancelled: true,
          running: false,
          loadingContext: false,

          entries: [
            ...investigation.entries,
            {
              event: 'research_cancelled',
              status: 'cancelled',
              run_id: investigation.runId,
              received: Date.now(),
            },
          ],
        },
      }
    })
  }

  const investigation =
    snapshot?.query === query &&
    snapshot.session === session
      ? snapshot.investigation
      : {
          ...freshRun(),

          result: reuse
            ? epochPreview(snapshot, query, session)
            : null,

          loadingContext: false,
          running: false,
        }

  return {
    investigation: {
      ...investigation,
      cancelledRuns: cancelledRuns.current,
    },

    cancelResearch,
    requestResearch,
    resetCache,
  }
}