import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AudioLines, BookOpen, ChartNoAxesColumnIncreasing, ChevronDown, FlaskConical, Landmark, Music2, ScrollText, Theater } from 'lucide-react'
import type { Agent, Claim, Context, Era, Recording, Research, Role, Trace } from './api'
import { agents, countryName, events, exclusionReasons, roles, statuses } from './labels'
import type { Investigation, JournalEntry } from './useInvestigation'
import type { ClassicalWork } from './classicalCatalog'

const cards = [
  { role: 'musicologist', title: 'Музыка', description: 'Композиция, исполнитель, жанр и популярность', Icon: Music2 },
  { role: 'historian', title: 'История', description: 'События эпохи и история создания песни', Icon: BookOpen },
  { role: 'cultural_expert', title: 'Культура', description: 'Искусство, кино и общественные тенденции', Icon: Theater },
  { role: 'economist', title: 'Экономика', description: 'Экономическая обстановка и уровень жизни', Icon: ChartNoAxesColumnIncreasing },
  { role: 'political_scientist', title: 'Политика', description: 'Внутренняя и международная обстановка', Icon: Landmark },
] as const
const allAgents: Agent[] = [...roles, 'factchecker']
const noData = 'Нет данных'
const tabLabels = { results: 'Результаты', context: 'Контекст', journal: 'Журнал событий' }
type Tab = keyof typeof tabLabels
const tabs: Tab[] = ['results', 'context', 'journal']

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
      <span>{claim.text}</span>{claim.sources.map(({ evidence_id, source }) =>
        <sup key={evidence_id}><a href={source.url} target="_blank" rel="noreferrer"
          aria-label={source.title}>[{sourceNumbers.get(source.source_id)}]</a></sup>)}
    </p>)}
    <ol className="report-sources">{sources.map(source =>
      <li key={source.source_id}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ol>
  </div>
}

function Results({ result, current, running, work }: {
  result: Research | null; current?: Recording; running: boolean; work: ClassicalWork | null
}) {
  const claims = result?.published_claims.filter(claim =>
    !claim.recording_id || claim.recording_id === current?.recording_id) ?? []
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
        : work && role === 'historian' ? 'События эпохи и история создания произведения' : description
      return <details key={role} className="result-card">
        <summary>
          <span className="card-icon"><Icon size={24} /></span>
          <span className="card-label"><strong>{title}</strong><span>{subtitle}</span></span>
          <ChevronDown className="disclosure" size={18} />
        </summary>
        <div className="card-content">
          {role === 'musicologist' && current && <p className="catalog-song">
            <strong>{current.artist} — {current.title}</strong> · {current.release_year}
          </p>}
          {general.length > 0 && <Claims claims={general} />}
          {!general.length && !(role === 'historian' && song.length > 0) && <p className="muted">{running
            ? 'Исследование идёт…'
            : role === 'musicologist' && song.length ? 'Сведения о создании и записи находятся в разделе «История».'
              : 'Нет опубликованных утверждений.'}</p>}
          {role === 'historian' && (work?.title ?? current?.title) && <div className="song-history">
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
            <div><dt>Источников передано</dt><dd>{agent?.source_count ?? (snapshots.length ? sources.length : noData)}</dd></div>
            <div><dt>Контекст инструмента</dt><dd>{contextBytes(snapshots)}</dd></div>
            <div><dt>Сформировано</dt><dd>{agent?.formed_claims ?? noData}</dd></div>
            <div><dt>Опубликовано</dt><dd>{agent?.published_claims ?? noData}</dd></div>
            <div><dt>Отклонено</dt><dd>{agent?.blocked_claims ?? noData}</dd></div>
          </dl>
          {code && <p className="muted"><code>{code}</code></p>}
          {result?.unavailable_sources?.includes(role) && <p className="muted">Часть внешних запросов или документов недоступна.</p>}
          <ContextSection label="Поисковые запросы">
            {agent?.search_queries?.length ? <ul>{agent.search_queries.map(query => <li key={query}>{query}</li>)}</ul>
              : <p>{noData}</p>}
          </ContextSection>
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
            {checks.length ? checks.map(check => {
              const claim = result?.published_claims.find(claim => claim.claim_id === check.published_claim_id)
              const input = check.context_ref && contexts.find(context => context.checked_claim_id === check.context_ref)
              return <div className="evidence" key={check.ref}>
                <strong>Тезис {check.ref} · {statuses[check.status === 'ok' ? check.verdict : check.status]}</strong>
                {claim && <p>{claim.text}</p>}
                <p>Передано на проверку · {check.cited_evidence_ids.join(', ') || '—'}</p>
                <p>В вердикте · {check.verdict_evidence_ids.join(', ') || '—'}</p>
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
            }) : <p>{noData}</p>}
          </ContextSection>
        </div>
      </details>
    })}
    <details className="inspect-card">
      <summary><strong>Фактчекер</strong> <span>{statuses[result?.verification_status ??
        trace.findLast(entry => entry.role === 'factchecker')?.status ?? 'not_run']}</span></summary>
      <div>
        <p>{scope || noData}</p>
        <p>Проверяет соответствие тезисов фрагментам источников.</p>
        <p>Тезисов получено · {result?.factchecks?.length ?? noData}</p>
        <p>Контекст проверок суммарно · {contextBytes(contexts.filter(context => context.role === 'factchecker'))}</p>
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
        </time><span>{entry.role ? agents[entry.role] : 'Исследование'}</span><span>{duration(entry.elapsed_ms)}</span></div>
        <p>{events[entry.event] ?? entry.event}{entry.status && ` · ${statuses[entry.status] ?? entry.status}`}</p>
        {entry.diagnostic_code && <code>{entry.diagnostic_code}</code>}
      </li>)}
    </ol> : <p className="empty-text">Событий пока нет.</p>}
  </div>
}

function ResearchWaiting({ waiting, retry }: { waiting: NonNullable<Investigation['waiting']>; retry: () => void }) {
  return <div className="lab-stage">
    <p>{waiting === 'retrying' ? 'Слот исследования занят. Повторим запрос автоматически.'
      : 'Слот исследования пока занят. Повторите запрос, когда он освободится.'}</p>
    {waiting === 'manual' && <button className="outline-button" type="button" onClick={retry}>Повторить исследование</button>}
  </div>
}

export function Lab({ subject, investigation, current, media, retry, cancel, mediaOnly = false }: {
  subject: Era | ClassicalWork; investigation: Investigation; current?: Recording; media: ReactNode
  retry: () => void; cancel: () => void; mediaOnly?: boolean
}) {
  const [tab, setTab] = useState<Tab>('results')
  const tabButtons = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({})
  const { entries, error, result, trace, waiting, cancelled } = investigation
  const running = !error && !result && !waiting && !cancelled
  const done = new Set(trace.filter(entry => entry.event === 'agent_finished').map(entry => entry.role))
  const active = roles.filter(role => !done.has(role) && trace.some(entry => entry.role === role && entry.event === 'agent_started'))
  const verification = trace.some(entry => entry.event === 'verification_started')
  const failed = !!error || result?.status === 'failed'
  const status = cancelled ? statuses.cancelled : waiting ? 'Ожидание слота' : failed ? 'Ошибка исследования' : running ? 'В процессе исследования'
    : result?.status === 'ok' ? 'Исследование завершено' : statuses[result?.status ?? ''] ?? 'Нет результатов'
  const work = 'id' in subject ? subject : null
  const title = 'country_key' in subject
    ? `${countryName(subject.country_key, subject.year)} • ${subject.year}` : subject.title
  const tone = cancelled ? 'empty' : failed ? 'failed' : result?.status ?? 'running'
  const missing = result?.status === 'partial' ? cards.filter(card =>
    !result.published_claims.some(claim => claim.role === card.role)).map(card => card.title) : []
  const stage = verification ? 'Фактчекер проверяет утверждения'
    : active.length ? active.map(role => agents[role]).join(', ')
    : done.size === roles.length ? 'Подготовка результатов' : 'Подключение к агентам…'
  return <aside className={`panel lab-panel ${mediaOnly ? 'media-only' : ''}`} aria-labelledby={mediaOnly ? 'media-title' : 'lab-title'}>
    {mediaOnly && <h2 className="media-only-title" id="media-title">Медиаплеер</h2>}
    <div className="lab-head" hidden={mediaOnly}>
      <div className="lab-title-row">
        <h2 id="lab-title">AI Lab</h2>
        <span className={`status-pill ${tone}`} role="status"><i />{status}</span>
      </div>
      <div className="lab-run"><strong>{title}</strong>
        <Stopwatch since={entries[0]?.received} elapsed={result?.elapsed_ms ?? ((error || cancelled) && entries.length
          ? entries.at(-1)!.received - entries[0].received : undefined)} />
      </div>
      {work && <p className="classic-period">{work.composer} · {work.country} · {work.period ?? work.year}</p>}
      <progress className={tone} aria-label="Прогресс исследования" max={roles.length}
        value={waiting ? 0 : running ? (done.size && !verification ? done.size : undefined) : roles.length} />
      {waiting && <ResearchWaiting waiting={waiting} retry={retry} />}
      {running && <p className="lab-stage">{stage}{done.size > 0 && ` · ${done.size} из ${roles.length} агентов завершили работу`}
        {' '}<button className="lab-action" type="button" onClick={cancel}>Отменить исследование</button>
      </p>}
      {cancelled && <button className="lab-action" type="button" onClick={retry}>Повторить исследование</button>}
      {!!missing.length && <p className="lab-stage">Без подтверждённых результатов · {missing.join(', ')}</p>}
      {failed && <div className="lab-error" role="alert">
        <p>{error || 'Агенты завершили работу с ошибкой.'}</p>
        <button className="outline-button" type="button" onClick={retry}>Повторить исследование</button>
      </div>}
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
        {id === 'results' && <Results result={result} current={current} running={running} work={work} />}
        {id === 'context' && <Inspector result={result} trace={trace} />}
        {id === 'journal' && <Journal entries={entries} />}
      </div>)}
    </div>
  </aside>
}

export function ExpandedLab({ investigation, retry, cancel }: { investigation: Investigation; retry: () => void; cancel: () => void }) {
  const { result, trace, runId, diagnostic, error, waiting, cancelled } = investigation
  const rows = result?.agent_trace ?? trace
  const stats = [
    ['Длительность', result ? duration(result.elapsed_ms) : noData],
    ['Вызовы LLM', result?.model_calls ?? (rows.length ? rows.filter(event => event.event === 'model_started').length : noData)],
    ['Вызовы инструментов', result?.tool_calls ?? (rows.length ? rows.filter(event => event.event === 'tool_started').length : noData)],
    ['Проверено', result?.verified_claims ?? noData],
    ['Опубликовано', result?.published_claims.length ?? noData],
    ['Заблокировано', result?.blocked_claims ?? noData],
  ]
  return <section className="panel expanded-lab">
    <header>
      <div className="eyebrow"><FlaskConical size={16} /> Инженерная наблюдаемость</div>
      <h1>AI Lab</h1>
      <p className="muted run-id">Run ID · <code>{runId || noData}</code></p>
      {error && <p className="inline-error">{error} {diagnostic && <code>{diagnostic}</code>}</p>}
      {waiting && <ResearchWaiting waiting={waiting} retry={retry} />}
      {cancelled && <p role="status">{statuses.cancelled}{' '}
        <button className="lab-action" type="button" onClick={retry}>Повторить исследование</button></p>}
      {!cancelled && !result && !error && !waiting &&
        <button className="lab-action" type="button" onClick={cancel}>Отменить исследование</button>}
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
        const state = agent?.status ?? latest?.status
        const code = agent?.diagnostic_code ?? latest?.diagnostic_code
        const calls = (kind: 'model' | 'tool') => agent?.[`${kind}_calls`] ??
          (latest ? rows.filter(event => event.role === role && event.event === `${kind}_started`).length : undefined)
        return <article key={role}>
          <strong>{agents[role]}</strong><span>{state ? statuses[state] ?? state : noData}</span>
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
          <td>{duration(entry.run_elapsed_ms)}</td><td>{agents[entry.role]}</td>
          <td>{events[entry.event] ?? entry.event}{entry.tool && ` · ${entry.tool}`}</td>
          <td>{statuses[entry.status] ?? entry.status}</td><td>{duration(entry.elapsed_ms)}</td>
          <td>{entry.diagnostic_code && <code>{entry.diagnostic_code}</code>}</td>
        </tr>)}</tbody>
      </table>
    </div> : <p className="empty-text">{noData}</p>}
    <h2><BookOpen size={18} /> Context Inspector</h2>
    <Inspector result={result} trace={rows} />
    <h2>Evaluation</h2>
    <p className="empty-text">{noData}</p>
  </section>
}
