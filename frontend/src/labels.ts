import type { Agent, Country, Role } from './api'

export const roles: Role[] = ['musicologist', 'historian', 'cultural_expert', 'economist', 'political_scientist']
export const agents: Record<Agent, string> = {
  musicologist: 'Музыковед',
  historian: 'Историк',
  cultural_expert: 'Культуролог',
  economist: 'Экономист',
  political_scientist: 'Политолог',
  factchecker: 'Фактчекер',
}
export const statuses: Record<string, string> = {
  model_reviewed: 'Проверено AI-фактчекером',
  unchecked: 'Без проверки AI-фактчекером',
  verified: 'Проверено фактчекером', source_linked: 'Есть источник · автоматическая проверка не завершена',
  blocked: 'Не опубликовано', unverified: 'Проверка не завершена',
  running: 'В работе', ok: 'Завершено', empty: 'Нет результатов', partial: 'Частичный результат',
  failed: 'Ошибка', error: 'Ошибка', timeout: 'Тайм-аут', denied: 'Отказ', invalid: 'Ошибка проверки', skipped: 'Пропущено',
  not_run: 'Ожидает запуска', supported: 'Подтверждено', contradicted: 'Опровергнуто', insufficient: 'Недостаточно данных',
  cancelled: 'Исследование отменено',
  hit: 'Попадание', miss: 'Промах',
}
export const events: Record<string, string> = {
  source_finished: 'Поиск источников завершён',
  source_started: 'Поиск источников',
  agent_started: 'Запуск агента', agent_finished: 'Завершение агента',
  model_started: 'Вызов LLM', model_finished: 'Ответ LLM',
  tool_started: 'Вызов инструмента', tool_finished: 'Ответ инструмента',
  verification_started: 'Начало проверки', verification_finished: 'Завершение проверки',
  research_started: 'Начало исследования', research_finished: 'Завершение исследования', error: 'Ошибка',
  research_cancelled: 'Отмена исследования',
  cache_hit: 'Cache hit', cache_miss: 'Cache miss',
  category_processed: 'Категория обработана', agent_preparing: 'Подготовка результата',
  verification_preparing: 'Применение Publication Gate',
}
export const exclusionReasons: Record<string, string> = {
  scope_mismatch: 'За пределами эпохи или роли', context_limit: 'Лимит контекста',
  missing_evidence: 'Нет свидетельства', missing_source: 'Нет источника',
}
export function countryName(country: Country, year: number) {
  if (country === 'US') return 'США'
  if (country === 'ENGLAND') return year >= 1980 ? 'Великобритания' : 'Англия'
  if (year < 1991) return 'СССР'
  return year === 1991 ? 'СССР → Россия' : 'Россия'
}
