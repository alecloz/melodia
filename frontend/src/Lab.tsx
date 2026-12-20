import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AudioLines, BookOpen, ChartNoAxesColumnIncreasing, ChevronDown, FlaskConical, Landmark, Music2, ScrollText, Theater } from 'lucide-react'
import type { Agent, Claim, Context, Era, Recording, Research, Role } from './api'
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
    <p>{claims.map(claim => <span key={claim.claim_id}>
      <span>{claim.text}</span>{claim.sources.map(({ evidence_id, source }) =>
        <sup key={evidence_id}><a href={source.url} target="_blank" rel="noreferrer"
          aria-label={source.title}>[{sourceNumbers.get(source.source_id)}]</a></sup>)}{' '}
    </span>)}</p>
    <ol className="report-sources">{sources.map(source =>
      <li key={source.source_id}><a href={source.url} target="_blank" rel="noreferrer">{source.title}</a></li>)}</ol>
  </div>
}

function Results({ result, current, running, classical }: {
  result: Research | null; current?: Recording; running: boolean; classical: boolean
}) {
  return <div className="result-cards">
    {cards.map(({ role, title, description, Icon }) => {
      const claims = result?.published_claims.filter(claim => claim.role === role &&
        (!claim.recording_id || claim.recording_id === current?.recording_id)) ?? []
      const general = role === 'historian' ? claims.filter(claim => !claim.recording_id) : claims
      const song = role === 'historian' ? claims.filter(claim => Boolean(claim.recording_id)) : []
      const subtitle = classical && role === 'musicologist' ? 'Форма, состав и особенности произведения'
        : classical && role === 'historian' ? 'События эпохи и история создания произведения' : description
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
          {general.length ? <Claims claims={general} /> :
            <p className="muted">{running ? 'Исследование идёт…' : 'Нет опубликованных утверждений.'}</p>}
          {role === 'historian' && current && <div className="song-history">
            <h4>История создания «{current.title}»</h4>
            {song.length ? <Claims claims={song} /> : <p className="muted">
              {running ? 'Проверяем материалы эпохи…' : 'Нет подтверждённых сведений о создании этой композиции.'}
            </p>}
          </div>}
        </div>
      </details>
    })}
  </div>
}

function Inspector({ contexts }: { contexts: Context[] | undefined }) {
  if (!contexts?.length) return <p className="empty-text">{noData}</p>
  const checks = new Map<string, Context[]>()
  for (const context of contexts) {
    if (context.role !== 'factchecker') continue
    const key = `${context.checked_claim_role ?? ''}:${context.checked_claim_id ?? ''}`
    checks.set(key, [...(checks.get(key) ?? []), context])
  }
  return <div className="inspector">
    {contexts.filter(context => context.role !== 'factchecker').map((context, index) =>
      <ContextDetails key={`${context.role}-${index}`} context={context} label={agents[context.role]} />)}
    {!!checks.size && <details className="inspect-card"><summary><strong>Фактчекер</strong> <span>{checks.size} утверждений</span></summary>
      <div className="inspector">{[...checks].map(([key, snapshots], index) => <details className="inspect-card" key={key}>
        <summary>{snapshots[0].checked_claim_role ? agents[snapshots[0].checked_claim_role] : 'Утверждение'} · {index + 1}</summary>
        <div>{snapshots.map((context, attempt) => <ContextDetails context={context} key={attempt} label={`Снимок ${attempt + 1}`} />)}</div>
      </details>)}</div>
    </details>}
  </div>
}

function ContextDetails({ context, label }: { context: Context; label: string }) {
  return <details className="inspect-card">
      <summary><strong>{label}</strong> <span>{context.size_bytes.toLocaleString('ru-RU')} байт</span></summary>
      <div>
        {context.country_key && <p>{countryName(context.country_key, context.year)} · {context.year}</p>}
        {context.materials?.map(material => <div className="evidence" key={material.evidence_id}>
          <p>{material.fragment}</p>
          <a href={material.source.url} target="_blank" rel="noreferrer">{material.source.title}</a>
        </div>)}
        <p className="muted">Свидетельства · {context.selected_evidence_ids.join(', ') || noData}</p>
        {!!context.selected_recording_ids.length && <p className="muted">Записи · {context.selected_recording_ids.join(', ')}</p>}
        {!!context.excluded.length && <div>
          <h4>Исключённые материалы</h4>
          <ul>{context.excluded.map((item, index) =>
            <li key={`${item.id}-${index}`}>{item.id} · {exclusionReasons[item.reason] ?? item.reason}</li>)}</ul>
        </div>}
      </div>
    </details>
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

export function Lab({ subject, investigation, current, media, retry, mediaOnly = false }: {
  subject: Era | ClassicalWork; investigation: Investigation; current?: Recording; media: ReactNode; retry: () => void; mediaOnly?: boolean
}) {
  const [tab, setTab] = useState<Tab>('results')
  const tabButtons = useRef<Partial<Record<Tab, HTMLButtonElement | null>>>({})
  const { entries, error, result, trace, waiting } = investigation
  const running = !error && !result && !waiting
  const done = new Set(trace.filter(entry => entry.event === 'agent_finished').map(entry => entry.role))
  const active = roles.filter(role => !done.has(role) && trace.some(entry => entry.role === role && entry.event === 'agent_started'))
  const verification = trace.some(entry => entry.event === 'verification_started')
  const failed = !!error || result?.status === 'failed'
  const status = waiting ? 'Ожидание слота' : failed ? 'Ошибка исследования' : running ? 'В процессе исследования'
    : result?.status === 'ok' ? 'Исследование завершено' : statuses[result?.status ?? ''] ?? 'Нет результатов'
  const work = 'id' in subject ? subject : null
  const title = 'country_key' in subject
    ? `${countryName(subject.country_key, subject.year)} • ${subject.year}` : subject.title
  const tone = failed ? 'failed' : result?.status === 'partial' ? 'partial' : result?.status ?? 'running'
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
        <Stopwatch since={entries[0]?.received} elapsed={result?.elapsed_ms ?? (error && entries.length
          ? entries.at(-1)!.received - entries[0].received : undefined)} />
      </div>
      {work && <p className="classic-period">{work.composer} · {work.country} · {work.period ?? work.year}</p>}
      <progress className={tone} aria-label="Прогресс исследования" max={roles.length}
        value={waiting ? 0 : running ? (done.size && !verification ? done.size : undefined) : roles.length} />
      {waiting && <ResearchWaiting waiting={waiting} retry={retry} />}
      {running && <p className="lab-stage">{stage}{done.size > 0 && ` · ${done.size} из ${roles.length} агентов завершили работу`}</p>}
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
        {id === 'results' && <Results result={result} current={current} running={running} classical={Boolean(work)} />}
        {id === 'context' && <Inspector contexts={result?.context_inspector} />}
        {id === 'journal' && <Journal entries={entries} />}
      </div>)}
    </div>
  </aside>
}

export function ExpandedLab({ investigation, retry }: { investigation: Investigation; retry: () => void }) {
  const { result, trace, runId, diagnostic, error, waiting } = investigation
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
    <Inspector contexts={result?.context_inspector} />
    <h2>Evaluation</h2>
    <p className="empty-text">{noData}</p>
  </section>
}
