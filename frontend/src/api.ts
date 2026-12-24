export type Country = 'US' | 'ENGLAND' | 'RU'
export type Era = { country_key: Country; year: number }
export type EraResearch = Era & { recording_id?: string }
export type ResearchPart = 'all' | 'epoch' | 'music'
export type ResearchQuery = (EraResearch & { part?: ResearchPart; force_refresh?: boolean }) | { work_id: string }
type ResearchTarget = { country_key: Country | null; year: number; work_id?: string | null; recording_id?: string | null }
export type Role = 'musicologist' | 'historian' | 'cultural_expert' | 'economist' | 'political_scientist'
export type Agent = Role | 'factchecker'
export type Source = { source_id: string; title: string; url: string }
export type Recording = {
  recording_id: string
  title: string
  artist: string
  release_year: number
  popularity_year?: number | null
  first_release_year?: number | null
  evidence_ids: string[]
}
export type Provider = 'yandex' | 'zvuk' | 'local' | 'bandcamp' | 'rutube' | 'youtube'
export type Candidate = {
  provider: Provider
  media_type: 'audio' | 'video'
  embed_url: string
  source_url: string
  verification?: 'source_found' | 'embed_confirmed' | 'playback_verified'
}
export type Narrative = {
  role: Role
  text: string
  review_status: 'model_reviewed' | 'unchecked'
  review_reason?: string | null
  recording_id?: string | null
  sources: { evidence_id: string; source: Source }[]
  origin: 'fresh' | 'cache'
}
export type Trace = {
  run_id: string
  role?: Agent | null
  event: string
  status: string
  elapsed_ms: number
  run_elapsed_ms: number
  call_count: number
  diagnostic_code?: string | null
  finish_reason?: string | null
  provider_stage?: string | null
  provider_request_id?: string | null
  provider_model?: string | null
  provider_http_status?: number | null
  tool?: string | null
  cache_scope?: 'epoch' | 'music' | null
  category_role?: Role | null
  claims?: Claim[] | null
  narrative?: Narrative | null
  research_ms?: number | null
  verification_ms?: number | null
}
export type Claim = {
  publication_status?: 'verified' | 'source_linked'
  claim_id: string
  role: Role
  text: string
  recording_id?: string | null
  music_entity?: 'composition' | 'recording' | 'album' | 'artist' | 'classical_work' | null
  music_category?: 'composition_creation' | 'recording_process' | 'musical_features' | 'premiere'
    | 'release' | 'popularity' | 'cultural_impact' | 'album_context' | null
  sources: { evidence_id: string; source: Source }[]
  origin?: 'cache' | 'research'
}
export type Context = ResearchTarget & {
  role: Agent
  size_bytes: number
  selected_evidence_ids: string[]
  selected_recording_ids: string[]
  materials?: { evidence_id: string; fragment: string; source: Source }[]
  excluded: { id: string; reason: string }[]
  checked_claim_id?: string | null
  checked_claim_role?: Role | null
  generation_messages?: { role: string; content: string }[]
  source_run_id?: string | null
  diagnostic_origin?: 'fresh' | 'cache' | null
  generation_call?: number | null
  generation_max_output_tokens?: number | null
  judge_messages?: { role: string; content: string }[]
  original_narrative?: string | null
  reviewed_narrative?: string | null
  review_status?: string | null
  review_reason?: string | null
  review_model_calls?: number | null
  recordings?: Pick<Recording, 'recording_id' | 'title' | 'artist' | 'release_year'>[]
}
export type Research = ResearchTarget & {
  country?: string | null
  run_id: string
  status: string
  verification_status: string
  recordings?: Recording[]
  published_claims: Claim[]
  narratives?: Narrative[]
  agents: {
    role: Role; status: string; diagnostic_code?: string | null; model_calls: number; tool_calls: number
    task?: string; search_queries?: string[]; found_documents?: number | null; source_count?: number
    search_providers?: string[]; external_search_calls?: number; search_ms?: number
    search_cache?: string; evidence_cache?: string; fallback_reason?: string | null
    original_metrics?: { external_search_calls?: number; model_calls?: number }
    discovered_urls?: string[]
    formed_claims?: number; published_claims?: number; blocked_claims?: number; publication_diagnostic?: string | null
    origin?: 'cache' | 'research'
  }[]
  agent_trace: Trace[]
  context_inspector: Context[]
  factchecks?: {
    publication_status?: 'verified' | 'source_linked' | 'blocked'
    ref: number; role: Role; context_ref?: string | null; published_claim_id?: string | null
    cited_evidence_ids: string[]; verdict_evidence_ids: string[]; verdict: string
    status: string; diagnostic_code?: string | null
  }[]
  model_calls: number
  tool_calls: number
  blocked_claims: number
  verified_claims?: number | null
  formed_claims?: number
  source_linked_claims?: number
  technical_errors?: number
  contradicted_claims?: number
  insufficient_claims?: number
  elapsed_ms: number
  source_count?: number
  unavailable_sources?: Role[]
  context_cache?: {
    epoch: 'hit' | 'partial' | 'miss'
    music: 'hit' | 'partial' | 'miss' | 'not_requested'
    avoided_agents: number
    planned_roles: Role[]
    ready_roles: Role[]
    snapshot_only: boolean
  } | null
  token_usage?: {
    prompt_tokens: number | null
    completion_tokens: number | null
    total_tokens?: number | null
    measured_calls: number
    complete?: boolean | null
  } | null
  timing?: ResearchTiming | null
}
export type ResearchTiming = { ttfvr_ms: number | null; total_ms: number; outcome: string }
export type ErrorDetails = { status: number; code: string; run_id?: string | null }

const errorMessages: Record<number, string> = {
  404: 'Запись больше не доступна в этой эпохе.',
  422: 'Не удалось обработать параметры запроса.',
  429: 'Сервис временно ограничил число запросов. Повторите попытку через несколько секунд.',
  500: 'Сервер не смог обработать запрос.',
  502: 'Сервер Melodia не отвечает.',
  503: 'Сервис исследования сейчас недоступен.',
}

export class ApiError extends Error {
  constructor(readonly details: ErrorDetails, readonly retryAfterMs = 0, readonly timing?: ResearchTiming) {
    super(errorMessages[details.status] ?? 'Не удалось выполнить запрос.')
  }
}

export function errorText(error: unknown) {
  return error instanceof ApiError
    ? error.message
    : 'Связь с сервером прервалась. Проверьте подключение и повторите попытку.'
}

async function request(
  path: string, signal: AbortSignal, body?: object,
  options?: { headers?: Record<string, string>; redirect?: RequestRedirect },
): Promise<Response> {
  const response = await fetch(`/api/${path}`, {
    ...options,
    signal,
    ...(body && {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...options?.headers },
      body: JSON.stringify(body),
    }),
  })
  if (!response.ok) {
    const data = await response.json().catch(() => undefined)
    const seconds = Number(response.headers.get('Retry-After'))
    const retryAfterMs = Number.isFinite(seconds) ? Math.min(30, Math.max(0, seconds)) * 1000 : 0
    throw new ApiError(data?.error ?? { status: response.status, code: `HTTP_${response.status}` }, retryAfterMs)
  }
  return response
}

async function json<T>(path: string, signal: AbortSignal, body?: object): Promise<T> {
  return (await request(path, signal, body)).json() as Promise<T>
}

export const health = (signal: AbortSignal) => json<{ status: 'ok' }>('health', signal)
export type Profile = { name: string; picture: string | null }
export const getProfile = (signal: AbortSignal) => json<{ user: Profile | null }>('auth/me', signal)
export const logout = (signal: AbortSignal) => request('auth/logout', signal, {})
export async function beginGoogleLogin(signal: AbortSignal) {
  const response = await request('auth/google/login', signal, {}, {
    headers: { Accept: 'application/json' },
    redirect: 'error',
  })
  const { authorization_url } = await response.json()
  const url = new URL(authorization_url)
  if (url.origin !== 'https://accounts.google.com' || url.pathname !== '/o/oauth2/v2/auth') {
    throw new Error('Invalid Google authorization endpoint')
  }
  return url.href
}
export const getEras = (signal: AbortSignal) => json<Era[]>('catalog/eras', signal)
export const getCatalog = (era: Era, signal: AbortSignal) =>
  json<{ recordings: Recording[] }>(`catalog?country_key=${era.country_key}&year=${era.year}`, signal)
export const getPlayback = (era: Era, recordingId: string, excluded: Provider[], signal: AbortSignal,
  failed: string[] = []) =>
  json<{ sources: Candidate[]; search_available?: boolean; saved_sources?: boolean }>('playback', signal, {
    ...era, recording_id: recordingId, excluded_providers: excluded, failed_embeds: failed,
  })

export function parseFrame(frame: string) {
  let name = 'message'
  const lines: string[] = []
  for (const line of frame.split(/\r?\n/)) {
    if (line.startsWith('event:')) name = line.slice(6).replace(/^ /, '')
    if (line.startsWith('data:')) lines.push(line.slice(5).replace(/^ /, ''))
  }
  return lines.length ? { name, data: JSON.parse(lines.join('\n')) } : null
}

function researchMatches(query: ResearchQuery, data: ResearchTarget) {
  return 'work_id' in query ? data.work_id === query.work_id :
    !data.work_id && data.country_key === query.country_key && data.year === query.year &&
    (data.recording_id ?? undefined) === query.recording_id
}

export async function getResearchContext(query: EraResearch, signal: AbortSignal): Promise<Research> {
  const result = await (await request('research/context', signal, query)).json()
  if (!result.context_cache || !researchMatches(query, result)) throw new Error('Invalid research context')
  return result
}

// Keep the admission key across same-tab navigation. It grants no access to research data.
let researchClient: string | undefined
function researchClientId() {
  if (researchClient) return researchClient
  researchClient = crypto.randomUUID()
  try {
    const key = 'melodia-research-client'
    const saved = sessionStorage.getItem(key)
    if (saved && /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(saved)) researchClient = saved
    else sessionStorage.setItem(key, researchClient)
  } catch {
    // The per-page key still prevents overlapping calls when storage is unavailable.
  }
  return researchClient
}

export async function researchStream(
  query: ResearchQuery,
  signal: AbortSignal,
  onStart: (id: string) => void,
  onTrace: (trace: Trace) => void,
): Promise<Research> {
  const classical = 'work_id' in query
  const response = await request(classical ? 'research/classical/stream' : 'research/stream', signal, query, {
    headers: { 'X-Melodia-Research-Client': researchClientId() },
  })
  if (!response.body || !response.headers.get('content-type')?.includes('text/event-stream')) {
    throw new Error('Expected SSE response')
  }
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  const separator = /\r?\n\r?\n/
  let buffer = ''
  let runId: string | undefined
  let matchedQuery = query
  try {
    while (true) {
      const { done, value } = await reader.read()
      if (done) throw new Error('Research stream ended before the terminal event')
      signal.throwIfAborted()
      buffer += decoder.decode(value, { stream: true })
      let end = separator.exec(buffer)
      while (end) {
        const event = parseFrame(buffer.slice(0, end.index))
        buffer = buffer.slice(end.index + end[0].length)
        end = separator.exec(buffer)
        if (!event) continue
        const { name, data } = event
        if (name === 'research_started' && !runId) {
          const candidate = !('work_id' in query) &&
            query.recording_id === undefined &&
            (query.part ?? 'all') === 'all' &&
            typeof data.recording_id === 'string' &&
            data.recording_id.length > 0
            ? { ...query, recording_id: data.recording_id }
            : query

          if (researchMatches(candidate, data)) {
            matchedQuery = candidate
            runId = data.run_id
            if (runId) onStart(runId)
          }
        }
        if (name === 'error' && (!data.error.run_id || !runId || data.error.run_id === runId)) {
          throw new ApiError(data.error, 0, data.timing)
        }
        if (!runId || data.run_id !== runId) continue
        if (name === 'research_finished' && researchMatches(matchedQuery, data)) return data
        if (name === data.event && (data.role || data.cache_scope)) onTrace(data)
      }
    }
  } finally {
    await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}


export async function clearResearchCache(era?: Era): Promise<{ deleted: number }> {
  const params = era
    ? '?' + new URLSearchParams({
        country_key: era.country_key,
        year: String(era.year),
      }).toString()
    : ''

  const response = await fetch(`/api/research/cache${params}`, {
    method: 'DELETE',
    credentials: 'same-origin',
    cache: 'no-store',
  })

  if (!response.ok) {
    const data = await response.json().catch(() => undefined)
    throw new ApiError(data?.error ?? {
      status: response.status,
      code: `HTTP_${response.status}`,
    })
  }

  return response.json()
}
