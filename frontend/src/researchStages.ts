import type { Agent, Era, Trace } from './api'
import { roles } from './labels'

const statuses = {
  musicologist: ['Пошёл искать нужную пластинку…', 'Выясняет, как появился этот хит…', 'Готовит музыкальные открытия…'],
  historian: ['Сдувает пыль с архивных документов…', 'Раскапывает самые интересные события эпохи…', 'Собирает историю по кусочкам…'],
  cultural_expert: ['Листает старые журналы и киноафиши…', 'Выясняет, чем жила молодёжь…', 'Собирает культурный портрет эпохи…'],
  economist: ['Достаёт калькулятор и старые ценники…', 'Считает, сколько стоило жить в ту эпоху…', 'Сводит дебет с кредитом…'],
  political_scientist: ['Отправляется в политические архивы…', 'Разбирается, кто и почему менял ход истории…', 'Готовит политическую сводку…'],
  factchecker: ['Проверяет источники…', 'Сопоставляет факты…', 'Проверяет сведения…'],
}

export function stageText(agent: Agent, phase: number, era?: Era) {
  if (agent === 'musicologist') {
    if (!era) return ['Подбирает материалы о произведении…', 'Изучает историю произведения…', 'Готовит музыкальную справку…'][phase]
    if (phase === 0) {
      if (era.year >= 2013) return 'Ищет тот самый трек в стриминге…'
      if (era.year >= 2008) return 'Загружает трек в MP3-плеер…'
      if (era.year >= 2000) return 'Ищет диск без царапин…'
      if (era.year >= 1990) return 'Перематывает кассету карандашом…'
    }
  }
  if (agent === 'political_scientist' && phase === 0 && era?.country_key === 'RU' && era.year <= 1990) {
    return 'Пытается получить допуск к архивам ЦК КПСС…'
  }
  return statuses[agent][phase]
}

export function activeStage(trace: Trace[]) {
  const active = new Map<Agent, number>()
  for (const { role, event } of trace) {
    if (!role) continue
    if (event === 'agent_started' || event === 'verification_started') active.set(role, 0)
    if (role === 'factchecker' && event === 'model_started' && active.has(role)) active.set(role, 1)
    if (role !== 'factchecker' && event === 'tool_finished' && active.has(role)) active.set(role, 1)
    if ((event === 'agent_preparing' || event === 'verification_preparing') && active.has(role)) active.set(role, 2)
    if (event === 'agent_finished' || event === 'verification_finished') active.delete(role)
  }
  const agent: Agent | undefined = roles.find(role => active.has(role)) ?? (active.has('factchecker') ? 'factchecker' : undefined)
  return { agent, phase: agent ? active.get(agent)! : 0, concurrentCheck: agent !== 'factchecker' && active.has('factchecker') }
}
