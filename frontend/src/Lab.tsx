import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AudioLines, BookOpen, ChartNoAxesColumnIncreasing, ChevronDown, FlaskConical, Landmark, Music2, ScrollText, Theater } from 'lucide-react'
import type { Agent, Claim, Context, Era, Narrative, Recording, Research, Role, Trace } from './api'
import { agents, countryName, events, exclusionReasons, roles, statuses } from './labels'
import type { Investigation, JournalEntry } from './useInvestigation'
import type { ClassicalWork } from './classicalCatalog'
import { activeStage, stageText } from './researchStages'

const cards = [
  { role: 'musicologist', title: 'Музыка', description: 'Композиция, исполнитель и история создания', Icon: Music2 },
  { role: 'historian', title: 'История', description: 'События эпохи и изменения в обществе', Icon: BookOpen },
  { role: 'cultural_expert', title: 'Культура', description: 'Искусство, кино и общественные тенденции', Icon: Theater },
  { role: 'economist', title: 'Экономика', description: 'Экономическая обстановка и уровень жизни', Icon: ChartNoAxesColumnIncreasing },
  { role: 'political_scientist', title: 'Политика', description: 'Внутренняя и международная обстановка', Icon: Landmark },
] as const
const allAgents: Agent[] = [...roles, 'factchecker']
const noData = 'Нет данных'
const tabLabels = { results: 'Результаты', context: 'Контекст', journal: 'Журнал событий' }
type Tab = keyof typeof tabLabels
const tabs: Tab[] = ['results', 'context', 'journal']
const contextNames = { epoch: 'Контекст эпохи', music: 'Контекст композиции' }
const cacheLabels = { hit: 'Попадание', partial: 'Частичное попадание', miss: 'Промах', not_requested: '—' }
type ResearchAction = () => void

function duration(ms: number | undefined) {
  return ms === undefined ? '—' : `${(ms / 1000).toLocaleString('ru-RU', { maximumFractionDigits: 2 })} с`
}

function Stopwatch({ since, elapsed }: { since?: number; elapsed?: number }) {
  const [now, setNow] = useState(Date.now)
  useEffect(() => {
    if (since === undefined || elapsed !== undefined) return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [since, elapsed])
  if (since === undefined && elapsed === undefined) return null
  const seconds = Math.floor((elapsed ?? Math.max(0, now - (since ?? now))) / 1000)
  return <time>{String(Math.floor(seconds / 60)).padStart(2, '0')}:{String(seconds % 60).padStart(2, '0')}</time>
}

function Claims({ claims }: { claims: Claim[] }) {
  const sources = [...new Map(claims.flatMap(claim => claim.sources)
    .map(({ source }) => [source.source_id, source] as const)).values()]
  const sourceNumbers = new Map(sources.map((source, index) => [source.source_id, index + 1]))
  return <div className="report">
    {claims.map(claim => <p key={claim.claim_id}>
      <small className="muted">{statuses[claim.publication_status ?? 'unverified']}</small><br />
      <span>{claim.text}</span>{claim.sources.map(({ evidence_id, source }) =>
        <sup key={evidence_id}><a href={source.url} target="_blank" rel="noreferrer"
          aria-label={source.title}>[{sourceNumbers.get(source.source_id)}]</a></sup>)}
    </p>)}
    <ol className="report-sources">{sources.map(source =>
      <li key={source.source_id}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ol>
  </div>
}

function NarrativeReport({ narrative }: { narrative: Narrative }) {
  const sources = [...new Map(narrative.sources
    .map(({ source }) => [source.source_id, source] as const)).values()]

  return <div className="report">
    <p className="muted">
      {narrative.review_status === 'model_reviewed'
        ? 'Проверено AI-фактчекером'
        : 'Без проверки AI-фактчекером'}
      {' · '}
      {narrative.origin === 'cache'
        ? 'Сохранённый результат' : 'Новое исследование'}
    </p>
    {narrative.text.split(/\r?\n/).filter(line => line.trim()).map((line, index) => {
      const clean = line.replace(/\*\*/g, '').trim()
      if (/^#{1,6}\s/.test(clean))
        return <h4 key={index}>{clean.replace(/^#{1,6}\s+/, '')}</h4>
      return <p key={index}>{clean}</p>
    })}
    {sources.length > 0 && <>
      <h4>Материалы исследования</h4>
      <p className="muted">Источники контекста, а не подтверждение каждого утверждения.</p>
      <ol className="report-sources">{sources.map(source =>
        <li key={source.source_id}>
          <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>
        </li>)}</ol>
    </>}
    <p className="muted">Рассказ может содержать неточности и интерпретации модели.</p>
  </div>
}

function researchErrorMessage(code?: string | null) {
  switch (code) {
    case 'MODEL_CONTENT_FILTER':
      return 'AI-провайдер ограничил генерацию материала. Найденные источники доступны во вкладке «Контекст».'
    case 'MODEL_HTTP_429':
      return 'AI-сервис временно перегружен. Повторите исследование позже.'
    case 'MODEL_TIMEOUT':
      return 'Превышено время ожидания ответа AI.'
    case 'MODEL_TRANSPORT':
      return 'Не удалось установить соединение с AI-сервисом.'
    default:
      return 'Не удалось завершить исследование категории.'
  }
}

function Results({ result, current, running, work, trace, cancelled }: {
  result: Research | null; current?: Recording; running: boolean; work: ClassicalWork | null
  trace: Trace[]; cancelled?: boolean
}) {
  const processed = trace.filter(event => event.event === 'category_processed')
  const live = processed.flatMap(event => event.claims ?? [])
  const replaced = new Set(live.map(claim => claim.role))
  const claims = [...(result?.published_claims ?? []).filter(claim => !replaced.has(claim.role)), ...live]
    .filter(claim => claim.role === 'musicologist'
      ? work ? true : claim.recording_id === current?.recording_id && !!current : !claim.recording_id)
  const narratives = [...new Map([
    ...(result?.narratives ?? []),
    ...processed.flatMap(event => event.narrative ? [event.narrative] : []),
  ].filter(item => item.role === 'musicologist'
    ? work ? true : !!current && item.recording_id === current.recording_id
    : !item.recording_id)
    .map(item => [item.role, item] as const)).values()]
  const opened = useRef(false)
  const userChose = useRef(false)
  const cardNodes = useRef<Partial<Record<Role, HTMLDetailsElement | null>>>({})
  const first = live[0]?.role ?? processed.find(event => event.narrative)?.narrative?.role
  useEffect(() => {
    if (!first || opened.current || userChose.current) return
    const node = cardNodes.current[first]
    if (node) node.open = true
    opened.current = true
  }, [first])
  const song = claims.filter(claim => claim.role === 'musicologist' &&
    (claim.music_category === 'composition_creation' || claim.music_category === 'recording_process') &&
    (work ? result?.work_id === work.id : Boolean(current && claim.recording_id === current.recording_id)))
  const moved = new Set(song.map(claim => claim.claim_id))
  return <div className="result-cards">
    {cards.map(({ role, title, description, Icon }) => {
      const general = claims.filter(claim => claim.role === role && !moved.has(claim.claim_id))
      if (role === 'musicologist') general.sort((a, b) =>
        Number(a.music_category === 'album_context') - Number(b.music_category === 'album_context'))
      const subtitle = work && role === 'musicologist' ? 'Форма, состав и особенности произведения'
        : description
      const findings = claims.filter(claim => claim.role === role)
      const narrative = narratives.find(item => item.role === role)
      const categoryEvent = processed.findLast(item => item.role === role)
      const diagnostic = categoryEvent?.diagnostic_code
      const failed = !narrative && !findings.length && (
        categoryEvent?.status === 'error' ||
        categoryEvent?.status === 'failed' ||
        categoryEvent?.status === 'timeout' ||
        categoryEvent?.status === 'denied'
      )
      const state = categoryEvent?.status ??
        (running && trace.findLast(event => event.category_role === role)?.event === 'verification_started' ? 'Проверка фактов'
          : running && trace.some(event => event.role === role && event.event === 'agent_started') ? 'Исследование'
            : cancelled ? 'cancelled' : running && !findings.length && !narrative ? 'Ожидание' : undefined)
      return <details key={role} className="result-card" ref={node => { cardNodes.current[role] = node }}>
        <summary onClick={() => { userChose.current = true }}>
          <span className={`card-icon ${(narrative || (findings.length && findings.every(c => c.publication_status === 'verified'))) ? 'is-ready' : 'is-pending'}`}>
            <Icon size={24} />
          </span>
          <span className="card-label"><strong>{title}</strong><span>{subtitle}</span></span>
          <ChevronDown className="disclosure" size={18} />
        </summary>
        <div className="card-content">
          <DocumentaryFallback result={result} role={role} running={running} />
          {state && <p className="muted">{statuses[state] ?? state}</p>}
          {!!findings.length && !!result?.context_cache &&
            <p className="muted">{findings[0].origin === 'cache' ? 'Сохранённые результаты' : 'Новое исследование'}</p>}
          {role === 'musicologist' && current && <p className="catalog-song">
            <strong>{current.artist} — {current.title}</strong>
            {current.popularity_year ? ` · Год популярности ${current.popularity_year}` : ` · ${current.release_year}`}
            {current.popularity_year && current.first_release_year ? ` · Первый релиз ${current.first_release_year}` : ''}
          </p>}
          {narrative && <NarrativeReport narrative={narrative} />}
          {!narrative && general.length > 0 && <Claims claims={general} />}
          {failed && <div className="report" role="status">
            <p>{researchErrorMessage(diagnostic)}</p>
            {diagnostic && <p className="muted"><code>{diagnostic}</code></p>}
          </div>}
          {!failed && !narrative && !general.length && !(role === 'musicologist' && (work || current)) &&
            <p className="muted">{running ? 'Исследование идёт…' : 'Нет опубликованных утверждений.'}</p>}
          {!failed && !narrative && role === 'musicologist' && (work?.title ?? current?.title) && <div className="song-history">
            <h4>История создания «{work?.title ?? current?.title}»</h4>
            {song.length ? <Claims claims={song} /> : <p className="muted">
              {running ? 'Проверяем сведения о создании и записи…' : 'Нет подтверждённых сведений о создании этой композиции.'}
            </p>}
          </div>}
        </div>
      </details>
    })}
  </div>
}


// A.6.37: source-only presentation when a provider declines generation.
// The actual agent error and evaluation metrics are intentionally preserved.
function DocumentaryFallback({ result, role, running }: {
  result: Research | null; role: Role; running: boolean
}) {
  if (running || !result || (role !== 'political_scientist' && role !== 'historian')) return null
  if (result.narratives?.some(n => n.role === role) ||
      result.published_claims.some(c => c.role === role)) return null
  const agent = result.agents.find(a => a.role === role)
  const blocked = agent?.diagnostic_code === 'MODEL_CONTENT_FILTER' ||
    agent?.publication_diagnostic === 'MODEL_CONTENT_FILTER' ||
    result.agent_trace.some(event =>
      event.role === role && event.diagnostic_code === 'MODEL_CONTENT_FILTER')
  if (!blocked) return null
  const materials = [...new Map(
    result.context_inspector.filter(c => c.role === role)
      .flatMap(c => c.materials ?? [])
      .filter(m => m.fragment.trim())
      .map(m => [m.evidence_id, m] as const)
  ).values()]
  if (!materials.length) return null
  return <section className="song-history" aria-label="Материалы без AI-обобщения">
    <h4>Исторические свидетельства</h4>
    <p className="muted">AI-провайдер ограничил генерацию. Ниже — фрагменты
      найденных источников, без AI-обобщения и без проверки фактчекером.</p>
    {materials.map(material => <div className="evidence" key={material.evidence_id}>
      <a href={material.source.url} target="_blank" rel="noopener noreferrer">
        {material.source.title}
      </a>
      {material.fragment.split(/\r?\n/).filter(line => line.trim()).map((line, i) =>
        <p key={i}>{line}</p>)}
    </div>)}
  </section>
}

function ContextSection({ label, children }: { label: string; children: ReactNode }) {
  return <details className="inspect-section"><summary>{label}</summary><div>{children}</div></details>
}

function contextBytes(contexts: Context[]) {
  return contexts.length ? `${contexts.reduce((total, context) => total + context.size_bytes, 0).toLocaleString('ru-RU')} байт` : noData
}

function Inspector({ result, trace }: { result: Research | null; trace: Trace[] }) {
  const contexts = result?.context_inspector ?? []
  const scope = result && `${result.country_key ? countryName(result.country_key, result.year) : result.country || noData} · ${result.year}`
  return <div className="inspector">
    {roles.map(role => {
      const agent = result?.agents.find(item => item.role === role)
      const latest = trace.findLast(entry => entry.role === role && entry.event.startsWith('agent_'))
      const status = agent?.status ?? latest?.status ?? 'not_run'
      const snapshots = contexts.filter(context => context.role === role)
      const materials = [...new Map(snapshots.flatMap(context => context.materials ?? [])
        .map(material => [material.evidence_id, material])).values()]
      const sources = [...new Map(materials.map(({ source }) => [source.source_id, source])).values()]
      const checks = result?.factchecks?.filter(check => check.role === role) ?? []
      const code = agent?.publication_diagnostic ?? agent?.diagnostic_code ?? latest?.diagnostic_code
      return <details className="inspect-card" key={role}>
        <summary><strong>{agents[role]}</strong> <span>{statuses[status] ?? status}</span></summary>
        <div>
          <p className="muted">{scope || noData}</p>
          <dl className="inspect-metrics">
            <div><dt>Найдено в поиске</dt><dd>{agent?.found_documents ?? noData}</dd></div>
            <div><dt>Провайдеры</dt><dd>{agent?.search_providers?.join(', ') || noData}</dd></div>
            <div><dt>Внешние запросы</dt><dd>{agent?.external_search_calls ?? noData}</dd></div>
            {agent?.original_metrics?.model_calls != null && <div>
              <dt>Исходный запуск</dt><dd>Поиск {agent.original_metrics.external_search_calls}, LLM {agent.original_metrics.model_calls}</dd>
            </div>}
            <div><dt>Поиск, мс</dt><dd>{agent?.search_ms ?? noData}</dd></div>
            <div><dt>Кэш поиска / свидетельств</dt><dd>{agent?.search_cache ?? noData} / {agent?.evidence_cache ?? noData}</dd></div>
            {agent?.fallback_reason && <div><dt>Резервный поиск</dt><dd>{agent.fallback_reason}</dd></div>}
            <div><dt>Источников передано</dt><dd>{agent?.source_count ?? (snapshots.length ? sources.length : noData)}</dd></div>
            <div><dt>Контекст инструмента</dt><dd>{contextBytes(snapshots)}</dd></div>
            {result?.narratives?.length ? <>
              <div><dt>Опубликовано рассказов</dt><dd>{result.narratives.filter(n => n.role === role).length}</dd></div>
              <div><dt>Объём текста, слов</dt><dd>{result.narratives.filter(n => n.role === role).reduce((sum, n) => sum + n.text.trim().split(/\s+/).filter(Boolean).length, 0)}</dd></div>
            </> : <div><dt>Сформировано</dt><dd>{agent?.formed_claims ?? noData}</dd></div>}
            {!result?.narratives?.length && <div><dt>Опубликовано тезисов</dt><dd>{agent?.published_claims ?? noData}</dd></div>}
            {!result?.narratives?.length && <div><dt>Отклонено тезисов</dt><dd>{agent?.blocked_claims ?? noData}</dd></div>}
          </dl>
          {code && <p className="muted"><code>{code}</code></p>}
          {result?.unavailable_sources?.includes(role) && <p className="muted">Часть внешних запросов или документов недоступна.</p>}
          <ContextSection label="Поисковые запросы">
            {agent?.search_queries?.length ? <ul>{agent.search_queries.map(query => <li key={query}>{query}</li>)}</ul>
              : <p>{noData}</p>}
          </ContextSection>
          {!!agent?.discovered_urls?.length && <ContextSection label="Найденные источники">
            <ul>{agent.discovered_urls.map(url => <li key={url}>
              <a href={url} target="_blank" rel="noopener noreferrer">{url}</a>
            </li>)}</ul>
          </ContextSection>}
          <ContextSection label="Использованные источники">
            {sources.length ? <ul>{sources.map(source => <li key={source.source_id}>
              <a href={source.url} target="_blank" rel="noreferrer">{source.title}</a>
            </li>)}</ul> : <p>{noData}</p>}
          </ContextSection>
          <ContextSection label="Входной контекст">
            <p>{agents[role]} · {scope || noData}</p>
            <p>{agent?.task || noData}</p>
            {snapshots.map((context, index) => <div key={index}>
              <p>{contextBytes([context])} · ID {context.selected_evidence_ids.join(', ') || '—'}</p>
              {context.recordings?.map(recording => <p key={recording.recording_id}>
                {recording.artist} — {recording.title} · {recording.release_year}
              </p>)}
              {!!context.excluded.length && <ul>{context.excluded.map((item, index) =>
                <li key={index}>{item.id} · {exclusionReasons[item.reason] ?? item.reason}</li>)}</ul>}
            </div>)}
          </ContextSection>
          <ContextSection label="Свидетельства">
            {materials.length ? materials.map(material => <div className="evidence" key={material.evidence_id}>
              <a href={material.source.url} target="_blank" rel="noreferrer">{material.source.title}</a> · <code>{material.evidence_id}</code>
              <p>{material.fragment}</p>
            </div>) : <p>{noData}</p>}
          </ContextSection>
          <ContextSection label="Результаты фактчекинга">
            {result?.narratives?.filter(n => n.role === role).map(n => <div className="evidence" key={n.role}>
              <strong>{n.review_status === 'model_reviewed' ? 'Проверено AI-фактчекером' : 'Без проверки'}</strong>
              <p>{n.origin === 'cache' ? 'Сохранённая проверка' : 'Текущее исследование'}</p>
              {n.review_reason && <code>{n.review_reason}</code>}
              <p>Материалов контекста: {n.sources.length}</p>
              <p>Проверка рассказа моделью не гарантирует достоверность каждого утверждения.</p>
            </div>)}
            {checks.length ? checks.map(check => {
              const claim = result?.published_claims.find(claim => claim.claim_id === check.published_claim_id)
              const input = check.context_ref && contexts.find(context => context.checked_claim_id === check.context_ref)
              return <div className="evidence" key={check.ref}>
                <strong>Тезис {check.ref} · {statuses[check.status === 'ok' ? check.verdict : check.status]}</strong>
                {check.publication_status && <p>{statuses[check.publication_status]}</p>}
                {claim && <p>{claim.text}</p>}
                <p>Передано на проверку · {check.cited_evidence_ids.join(', ') || '—'}</p>
                <p>Связанные материалы · {check.verdict_evidence_ids.join(', ') || '—'}</p>
                {input && <p className="muted">Контекст фактчекера · {contextBytes([input])} · ID {input.selected_evidence_ids.join(', ')}</p>}
                {input && <ContextSection label="Материалы проверки">
                  {input.materials?.filter(material => check.cited_evidence_ids.includes(material.evidence_id) ||
                    check.verdict_evidence_ids.includes(material.evidence_id)).map(material => <div key={material.evidence_id}>
                    <a href={material.source.url} target="_blank" rel="noreferrer">{material.source.title}</a> · <code>{material.evidence_id}</code>
                    <p>{material.fragment}</p>
                  </div>)}
                </ContextSection>}
                {check.diagnostic_code && <code>{check.diagnostic_code}</code>}
              </div>
            }) : !result?.narratives?.some(n => n.role === role) && <p>{noData}</p>}
          </ContextSection>
        </div>
      </details>
    })}
    <details className="inspect-card">
      <summary><strong>Фактчекер</strong> <span>{statuses[result?.verification_status ??
        trace.findLast(entry => entry.role === 'factchecker')?.status ?? 'not_run']}</span></summary>
      <div>
        <p>{scope || noData}</p>
        <p>{result?.narratives?.length
          ? 'LLM-as-Judge: проверяет рассказы, исправляет ошибки и сохраняет содержательность.'
          : 'Проверяет соответствие тезисов фрагментам источников.'}</p>
        {result?.narratives?.length ? <>
          <p>Рассказов проверено · {result.narratives.filter(n => n.review_status === 'model_reviewed').length}</p>
          <p>Рассказов без проверки · {result.narratives.filter(n => n.review_status === 'unchecked').length}</p>
        </> : <p>Тезисов получено · {result?.factchecks?.length ?? noData}</p>}
        <p>Контекст проверок суммарно · {contextBytes(contexts.filter(context => context.role === 'factchecker'))}</p>
        {contexts.filter(context =>
          context.role === 'factchecker' && context.judge_messages?.length
        ).map((context, index) => <ContextSection
          key={index}
          label={`Проверка: ${context.checked_claim_role ? agents[context.checked_claim_role] : 'Рассказ'}`}
        >
          <dl className="inspect-metrics">
            <div><dt>Статус проверки</dt><dd>{statuses[context.review_status ?? ''] ?? context.review_status ?? noData}</dd></div>
            <div><dt>Входной текст</dt><dd>{contextBytes([context])}</dd></div>
            <div><dt>Вызовы LLM</dt><dd>{context.review_model_calls ?? noData}</dd></div>
            <div><dt>Свидетельства</dt><dd>{context.selected_evidence_ids.length}</dd></div>
          </dl>
          {context.review_reason && <p><code>{context.review_reason}</code></p>}
          {context.judge_messages?.map((message, messageIndex) =>
            <ContextSection key={messageIndex}
              label={message.role === 'system' ? 'System Prompt' : 'User Prompt'}>
              <pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{message.content}</pre>
            </ContextSection>
          )}
          <ContextSection label="Исходный рассказ">
            <p style={{ whiteSpace: 'pre-wrap' }}>{context.original_narrative ?? noData}</p>
          </ContextSection>
          <ContextSection label="Рассказ после проверки">
            <p style={{ whiteSpace: 'pre-wrap' }}>{context.reviewed_narrative ?? noData}</p>
          </ContextSection>
          <p className="muted">Размер текстовых сообщений UTF-8, без служебных данных API. Контекст одной проверки; повторные попытки учитываются отдельно в числе вызовов.</p>
        </ContextSection>)}
        {!!result?.narratives?.some(n => n.origin === 'cache') &&
          <p className="muted">Для сохранённых рассказов исходный контекст проверки может быть недоступен. Повторные вызовы LLM не выполняются.</p>}
      </div>
    </details>
  </div>
}

function Journal({ entries }: { entries: JournalEntry[] }) {
  const [filter, setFilter] = useState<Agent | ''>('')
  const shown = filter ? entries.filter(entry => entry.role === filter) : entries
  return <div className="journal">
    <div className="journal-filter"><label htmlFor="journal-agent">Агент</label>
      <select id="journal-agent" value={filter} onChange={event => setFilter(event.target.value as Agent | '')}>
        <option value="">Все агенты</option>
        {allAgents.map(role => <option key={role} value={role}>{agents[role]}</option>)}
      </select>
    </div>
    {shown.length ? <ol className="event-list" tabIndex={0} aria-label="События исследования">
      {shown.map((entry, index) => <li key={index}>
        <div><time dateTime={new Date(entry.received).toISOString()}>
          {new Date(entry.received).toLocaleTimeString('ru-RU')}
        </time><span>{entry.cache_scope ? contextNames[entry.cache_scope] : entry.role ? agents[entry.role] : 'Исследование'}</span>
          <span>{entry.cache_scope ? '—' : duration(entry.elapsed_ms)}</span></div>
        <p>{events[entry.event] ?? entry.event}{entry.status && ` · ${statuses[entry.status] ?? entry.status}`}</p>
        {entry.diagnostic_code && <code>{entry.diagnostic_code}</code>}
      </li>)}
    </ol> : <p className="empty-text">Событий пока нет.</p>}
  </div>
}

function ResearchWaiting({ waiting }: { waiting: NonNullable<Investigation['waiting']> }) {
  return <div className="lab-stage">
    <p>{waiting === 'retrying' ? 'Слот исследования занят. Повторим запрос автоматически.'
      : 'Слот исследования пока занят. Повторите запрос, когда он освободится.'}</p>
  </div>
}

function ContextActions({ investigation, research }: {
  investigation: Investigation; research?: ResearchAction
}) {
  if (!research || investigation.running || investigation.loadingContext || investigation.waiting === 'retrying') return null
  return <div className="context-actions">
    <button className="outline-button" type="button" onClick={research}>
      Исследовать
    </button>
  </div>
}

export function Lab({ subject, investigation, current, media, cancel, research, mediaOnly = false }: {
  subject: Era | ClassicalWork; investigation: Investigation; current?: Recording; media: ReactNode
  cancel: () => void; research?: ResearchAction; mediaOnly?: boolean
}) {
  const [tab, setTab] = useState<Tab>('results')
  const tabButtons = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({})
  const { entries, error, result, trace, waiting, cancelled } = investigation
  const running = investigation.running ?? (!error && !result && !waiting && !cancelled)
  const done = new Set([...(result?.context_cache?.ready_roles ?? []),
    ...trace.filter(entry => entry.event === 'category_processed').map(entry => entry.role)])
  const active = activeStage(trace)
  const failed = !!error || result?.status === 'failed'
  const status = cancelled ? statuses.cancelled : waiting ? 'Ожидание слота' : failed ? 'Ошибка исследования' : running ? 'В процессе исследования'
    : investigation.loadingContext ? 'Загрузка контекста'
    : result?.context_cache?.snapshot_only && (result.published_claims.length || result.narratives?.length) ? 'Сохранённые результаты'
    : research && (!result || result.context_cache?.snapshot_only) ? 'Ожидает ручного запуска'
    : result?.status === 'ok' ? 'Исследование завершено' : statuses[result?.status ?? ''] ?? 'Нет результатов'
  const work = 'id' in subject ? subject : null
  const title = 'country_key' in subject
    ? `${countryName(subject.country_key, subject.year)} • ${subject.year}` : subject.title
  const tone = cancelled ? 'empty' : failed ? 'failed' : result?.status ?? 'running'
  const missing = !running && result?.status === 'partial' ? cards.filter(card =>
    !result.published_claims.some(claim => claim.role === card.role) && !result.narratives?.some(item => item.role === card.role)).map(card => card.title) : []
  const stage = active.agent ? `${agents[active.agent]} · ${stageText(active.agent, active.phase,
    'country_key' in subject ? subject : undefined)}` : ''
  return <aside className={`panel lab-panel ${mediaOnly ? 'media-only' : ''}`} aria-labelledby={mediaOnly ? 'media-title' : 'lab-title'}>
    {mediaOnly && <h2 className="media-only-title" id="media-title">Медиаплеер</h2>}
    <div className="lab-head" hidden={mediaOnly}>
      <div className="lab-title-row">
        <h2 id="lab-title">AI Lab</h2>
        <span className={`status-pill ${tone}`} role="status"><i />{status}</span>
      </div>
      <div className="lab-run"><strong>{title}</strong>
        {(running || !result?.context_cache?.snapshot_only) && <Stopwatch since={entries[0]?.received}
          elapsed={running ? undefined : result?.elapsed_ms ?? ((error || cancelled) && entries.length
            ? entries.at(-1)!.received - entries[0].received : undefined)} />}
      </div>
      {work && <p className="classic-period">{work.composer} · {work.country} · {work.period ?? work.year}</p>}
      <progress className={tone} aria-label="Прогресс исследования" max={5}
        value={done.size} />
      {waiting && <ResearchWaiting waiting={waiting} />}
      {running && stage && <p className="lab-stage">{stage}</p>}
      {(running || done.size > 0) && <p className="lab-stage">Обработано категорий: {done.size} из 5</p>}
      {(running || waiting === 'retrying') && <button className="lab-action" type="button" onClick={cancel}>Отменить исследование</button>}
      {!!missing.length && <p className="lab-stage">Без подтверждённых результатов · {missing.join(', ')}</p>}
      {failed && <div className="lab-error" role="alert">
        <p>{error || 'Агенты завершили работу с ошибкой.'}</p>
      </div>}
      <ContextActions investigation={investigation} research={research} />
    </div>
    <div className="lab-media">{media}</div>
    <div className="lab-body" hidden={mediaOnly}>
      <div className="lab-tabs" role="tablist" aria-label="Материалы исследования" onKeyDown={event => {
        const index = tabs.indexOf(tab)
        const next = { ArrowRight: tabs[(index + 1) % tabs.length], ArrowLeft: tabs[(index + tabs.length - 1) % tabs.length],
          Home: tabs[0], End: tabs[tabs.length - 1] }[event.key]
        if (next) {
          event.preventDefault()
          setTab(next)
          tabButtons.current[next]?.focus()
        }
      }}>
        {tabs.map(id => <button key={id} id={`tab-${id}`} type="button" role="tab" aria-selected={tab === id}
          aria-controls={`panel-${id}`} tabIndex={tab === id ? 0 : -1}
          ref={node => { tabButtons.current[id] = node }}
          onClick={() => setTab(id)}>{tabLabels[id]}</button>)}
      </div>
      {tabs.map(id => <div key={id} id={`panel-${id}`} role="tabpanel" tabIndex={0} aria-labelledby={`tab-${id}`} hidden={tab !== id}>
        {id === 'results' && <Results result={result} current={current} running={running} work={work} trace={trace} cancelled={cancelled} />}
        {id === 'context' && <Inspector result={result} trace={trace} />}
        {id === 'journal' && <Journal entries={entries} />}
      </div>)}
    </div>
  </aside>
}


function Evaluation({ result }: { result: Research | null }) {
  if (!result) {
    return <p className="empty-text">Оценка доступна после завершения исследования.</p>
  }

  const narratives = result.narratives ?? []
  const expectedRoles = roles.filter(role =>
    role !== 'musicologist' || !!result.recording_id || !!result.work_id
  )

  const reports = expectedRoles.flatMap(role => {
    const narrative = narratives.find(n => n.role === role && n.text.trim())
    return narrative ? [narrative] : []
  })

  const total = reports.length
  const expected = expectedRoles.length

  const wordCount = (value: string) =>
    value.trim().split(/\s+/).filter(Boolean).length

  const ratio = (value: number, denominator: number) =>
    denominator
      ? `${value}/${denominator} · ${Math.round(value / denominator * 100)}%`
      : 'Н/Д'

  const successful = expectedRoles.filter(role =>
    result.agents.some(agent => agent.role === role && agent.status === 'ok')
  ).length

  const sufficient = reports.filter(n => {
    const count = wordCount(n.text)
    return count >= 300 && count <= 500
  }).length

  const sourced = reports.filter(n => n.sources.length > 0).length
  const reviewed = reports.filter(n => n.review_status === 'model_reviewed').length
  const cached = reports.filter(n => n.origin === 'cache').length
  const fresh = reports.filter(n => n.origin === 'fresh')

  const observable = fresh.filter(n =>
    result.context_inspector.some(context =>
      context.role === 'factchecker' &&
      context.checked_claim_role === n.role &&
      !!context.judge_messages?.length
    )
  ).length

  const snapshot = result.context_cache?.snapshot_only
  const elapsed = result.timing?.total_ms ?? result.elapsed_ms
  const latencyAvailable = !snapshot && fresh.length > 0 &&
    Number.isFinite(elapsed) && elapsed >= 0

  const metrics = [
    ['Completeness', ratio(total, expected), 'Полнота категорий'],
    ['Agent Success Rate', ratio(successful, expected), 'Успешные агенты'],
    ['Content Volume', ratio(sufficient, total), 'Целевой объём 300–500 слов'],
    ['Source Coverage', ratio(sourced, total), 'Рассказы с источниками'],
    ['AI Review Coverage', ratio(reviewed, total), 'Проверено LLM-as-Judge'],
    ['Research Latency',
      latencyAvailable ? duration(elapsed) : 'Н/Д',
      latencyAvailable
        ? elapsed <= 60000 ? 'Цель ≤ 60 с достигнута' : 'Цель ≤ 60 с превышена'
        : 'Нет нового исследования'],
    ['Context Observability', ratio(observable, fresh.length), 'Контекст новых проверок'],
    ['Cache Efficiency', ratio(cached, total), 'Доля повторно использованных рассказов'],
  ]

  return <div className="evaluation">
    <p className="muted">
      Детерминированная оценка результатов исследования.
      Дополнительные вызовы LLM не требуются.
    </p>

    {snapshot && <p className="muted">
      Оценка сохранённых результатов, а не нового запуска.
    </p>}

    <dl className="metric-grid">
      {metrics.map(([label, value, description]) =>
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
          <small>{description}</small>
        </div>
      )}
    </dl>

    <h3>Оценка по категориям</h3>

    <div className="trace-table" tabIndex={0} aria-label="Evaluation">
      <table>
        <thead>
          <tr>
            <th>Категория</th>
            <th>Слов</th>
            <th>Источников</th>
            <th>AI-проверка</th>
            <th>Объём</th>
            <th>Происхождение</th>
          </tr>
        </thead>
        <tbody>
          {expectedRoles.map(role => {
            const narrative = reports.find(n => n.role === role)
            const words = narrative ? wordCount(narrative.text) : 0
            const sources = narrative
              ? new Set(narrative.sources.map(item => item.source.source_id)).size
              : 0

            return <tr key={role}>
              <td>{agents[role]}</td>
              <td>{narrative ? words : '—'}</td>
              <td>{narrative ? sources : '—'}</td>
              <td>{narrative
                ? narrative.review_status === 'model_reviewed'
                  ? 'Проверено AI' : 'Без проверки'
                : 'Нет рассказа'}</td>
              <td>{!narrative ? 'Н/Д'
                : words < 300 ? 'Ниже цели'
                : words > 500 ? 'Выше цели'
                : 'В пределах цели'}</td>
              <td>{narrative
                ? narrative.origin === 'cache' ? 'Кэш' : 'Новый'
                : '—'}</td>
            </tr>
          })}
        </tbody>
      </table>
    </div>

    <p className="muted">
      Метрики оценивают полноту, объём, покрытие источниками,
      наблюдаемость и производительность.
      AI-проверка не является гарантией фактической достоверности.
      Целевой объём и длительность не блокируют публикацию.
    </p>
  </div>
}

export function ExpandedLab({ investigation, cancel, research }: {
  investigation: Investigation; cancel: () => void; research?: ResearchAction
}) {
  const { result, trace, runId, diagnostic, error, waiting, cancelled } = investigation
  const currentRun = investigation.running || waiting
  const completed = currentRun ? null : result
  const rows = completed?.agent_trace ?? trace
  const cache = result?.context_cache
  const tokens = result?.token_usage
  const timing = investigation.timing ?? completed?.timing
  const firstResult = rows.find(event => event.event === 'category_processed' &&
    (event.claims?.some(claim => claim.publication_status === 'verified') ||
      event.narrative?.review_status === 'model_reviewed'))
  const stats = [
    ['Длительность', completed && !cache?.snapshot_only ? duration(completed.elapsed_ms) : noData],
    ['Первый проверенный результат (AI)', timing?.ttfvr_ms != null ? duration(timing.ttfvr_ms) : firstResult ? duration(firstResult.run_elapsed_ms) : noData],
    ['Total Research Time', timing ? duration(timing.total_ms) : noData],
    ['Время ожидания слота', duration(investigation.slotWaitMs)],
    ['Отменено в этой вкладке', investigation.cancelledRuns ?? 0],
    ['Причина завершения', investigation.cancelled ? statuses.cancelled : timing ? statuses[timing.outcome] ?? timing.outcome : noData],
    ['Вызовы LLM', completed?.model_calls ?? (rows.length ? rows.filter(event => event.event === 'model_started').length : noData)],
    ['Вызовы инструментов', completed?.tool_calls ?? (rows.length ? rows.filter(event => event.event === 'tool_started').length : noData)],
    ...(result?.narratives?.length ? [
      ['Опубликовано рассказов', result.narratives.length],
      ['Проверено AI-фактчекером', result.narratives.filter(n => n.review_status === 'model_reviewed').length],
      ['Без проверки', result.narratives.filter(n => n.review_status === 'unchecked').length],
      ['Новых рассказов', result.narratives.filter(n => n.origin === 'fresh').length],
      ['Рассказов из кэша', result.narratives.filter(n => n.origin === 'cache').length],
      ['Объём текста, слов', result.narratives.reduce((sum, n) => sum + n.text.trim().split(/\s+/).filter(Boolean).length, 0)],
    ] : [
    ['Сформировано', result?.formed_claims ?? noData],
    ['Подтверждено', result?.verified_claims ?? noData],
    ['Опровергнуто', result?.contradicted_claims ?? noData],
    ['Недостаточно доказательств', result?.insufficient_claims ?? noData],
    ['Технические ошибки проверки', result?.technical_errors ?? noData],
    ['Опубликовано с источником без проверки', result?.source_linked_claims ?? noData],
    ['Опубликовано', result?.published_claims.length ?? noData],
    ['Заблокировано', result?.blocked_claims ?? noData],
    ]),
    ...(cache ? [
      ['Epoch Context Cache Hit', cacheLabels[cache.epoch]],
      ['Music Context Cache Hit', cacheLabels[cache.music]],
      ['Исключено повторных запусков', cache.avoided_agents],
      ['Токены входа / выхода', tokens ? `${tokens.prompt_tokens ?? '—'} / ${tokens.completion_tokens ?? '—'}` : noData],
    ] : []),
  ]
  return <section className="panel expanded-lab">
    <header>
      <div className="eyebrow"><FlaskConical size={16} /> Инженерная наблюдаемость</div>
      <h1>AI Lab</h1>
      <p className="muted run-id">Run ID · <code>{runId || noData}</code></p>
      {error && <p className="inline-error">{error} {diagnostic && <code>{diagnostic}</code>}</p>}
      {waiting && <ResearchWaiting waiting={waiting} />}
      {cancelled && <p role="status">{statuses.cancelled}</p>}
      {((investigation.running ?? (!cancelled && !result && !error && !waiting)) || waiting === 'retrying') &&
        <button className="lab-action" type="button" onClick={cancel}>Отменить исследование</button>}
      <ContextActions investigation={investigation} research={research} />
    </header>
    <dl className="metric-grid">
      {stats.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
    <h2><AudioLines size={18} /> Состояние агентов</h2>
    <div className="agent-grid">
      {allAgents.map(role => {
        const agent = result?.agents.find(item => item.role === role as Role)
        const latest = rows.findLast(event => event.role === role && (
          event.event.startsWith('agent_') || event.event.startsWith('verification_')
        ))
        const state = latest?.status ?? agent?.status
        const code = latest?.diagnostic_code ?? agent?.diagnostic_code
        const calls = (kind: 'model' | 'tool') => currentRun && latest
          ? rows.filter(event => event.role === role && event.event === `${kind}_started`).length
          : agent?.[`${kind}_calls`] ?? (latest ? rows.filter(event =>
            event.role === role && event.event === `${kind}_started`).length : undefined)
        return <article key={role}>
          <strong>{agents[role]}</strong><span>{agent?.origin === 'cache' && !latest ? 'Из кэша' : state ? statuses[state] ?? state : noData}</span>
          <small>LLM · {calls('model') ?? '—'} / Инструменты · {calls('tool') ?? '—'}</small>
          {code && <code>{code}</code>}
        </article>
      })}
    </div>
    <h2><ScrollText size={18} /> Agent Trace</h2>
    {rows.length ? <div className="trace-table" tabIndex={0} aria-label="Agent Trace">
      <table>
        <thead><tr><th>От запуска</th><th>Агент</th><th>Событие</th><th>Статус</th><th>Длительность</th><th>Диагностика</th></tr></thead>
        <tbody>{rows.map((entry, index) => <tr key={index}>
          <td>{entry.cache_scope ? '—' : duration(entry.run_elapsed_ms)}</td>
          <td>{entry.cache_scope ? contextNames[entry.cache_scope] : entry.role ? agents[entry.role] : 'Исследование'}</td>
          <td>{events[entry.event] ?? entry.event}{entry.tool && ` · ${entry.tool}`}</td>
          <td>{statuses[entry.status] ?? entry.status}</td><td>{entry.event === 'category_processed'
            ? `Исследование ${duration(entry.research_ms ?? undefined)} · Проверка ${duration(entry.verification_ms ?? undefined)}`
            : duration(entry.elapsed_ms)}</td>
          <td>{entry.diagnostic_code && <code>{entry.diagnostic_code}</code>}</td>
        </tr>)}</tbody>
      </table>
    </div> : <p className="empty-text">{noData}</p>}
    <h2><BookOpen size={18} /> Context Inspector</h2>
    <Inspector result={result} trace={rows} />
    <h2>Evaluation</h2>
    <Evaluation result={completed} />
  </section>
}
