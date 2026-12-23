import { expect, test } from 'vitest'
import type { Trace } from './api'
import { activeStage, stageText } from './researchStages'

test.each([
  [1960, 'Пошёл искать нужную пластинку…'], [1989, 'Пошёл искать нужную пластинку…'],
  [1990, 'Перематывает кассету карандашом…'], [1999, 'Перематывает кассету карандашом…'],
  [2000, 'Ищет диск без царапин…'], [2007, 'Ищет диск без царапин…'],
  [2008, 'Загружает трек в MP3-плеер…'], [2012, 'Загружает трек в MP3-плеер…'],
  [2013, 'Ищет тот самый трек в стриминге…'], [2020, 'Ищет тот самый трек в стриминге…'],
] as const)('uses the approved musicologist status for %s', (year, label) => {
  expect(stageText('musicologist', 0, { year, country_key: 'RU' })).toBe(label)
})

test('selects one priority role using actual events and distinguishes classical and Soviet statuses', () => {
  const trace = [
    { event: 'verification_started', role: 'factchecker' },
    { event: 'agent_started', role: 'historian' },
    { event: 'tool_finished', role: 'historian' },
  ] as Trace[]
  expect(activeStage(trace)).toEqual({ agent: 'historian', phase: 1, concurrentCheck: true })
  expect(activeStage([...trace, { event: 'agent_finished', role: 'historian' } as Trace]).agent).toBe('factchecker')
  expect(stageText('musicologist', 0)).toBe('Подбирает материалы о произведении…')
  expect(stageText('political_scientist', 0, { year: 1990, country_key: 'RU' })).toContain('ЦК КПСС')
  expect(stageText('political_scientist', 0, { year: 1991, country_key: 'RU' })).toBe('Отправляется в политические архивы…')
  expect(stageText('political_scientist', 0, { year: 1980, country_key: 'ENGLAND' })).toBe('Отправляется в политические архивы…')
})
