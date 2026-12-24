import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { AudioLines, BookOpen, ChartNoAxesColumnIncreasing, ChevronDown, FlaskConical, Landmark, Music2, ScrollText, Theater } from 'lucide-react'
import type { Agent, Claim, Context, Era, Narrative, Recording, Research, Role, Trace } from './api'
import { clearResearchCache, ApiError, errorText } from './api'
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