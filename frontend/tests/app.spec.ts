import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Era, Recording } from '../src/api'

const kino: Recording = { recording_id: 'kino', title: 'Группа крови', artist: 'Кино', release_year: 1988, evidence_ids: [] }
const second: Recording = { ...kino, recording_id: 'other', title: 'Вторая композиция' }
const queen: Recording = { recording_id: 'queen', title: 'Bohemian Rhapsody', artist: 'Queen', release_year: 1975, evidence_ids: [] }
const source = { source_id: 'test-source', title: 'Источник теста', url: 'https://example.test/article' }
const sse = (event: string, value: object) => `event: ${event}\ndata: ${JSON.stringify(value)}\n\n`

async function fixtures(page: Page, options: { long?: boolean; status?: string } = {}) {
  const runs: Era[] = []
  await page.route('https://bandcamp.com/**', route => route.fulfill({ contentType: 'text/html', body: 'Test audio embed' }))
  await page.route('https://rutube.ru/**', route => route.fulfill({
    contentType: 'text/html',
    body: "<script>parent.postMessage({type:'player:ready'}, new URL(document.referrer).origin)</script>",
  }))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    switch (url.pathname) {
      case '/api/health':
        return route.fulfill({ json: { status: 'ok' } })
      case '/api/catalog/eras':
        return route.fulfill({ json: [{ country_key: 'RU', year: 1988 }, { country_key: 'ENGLAND', year: 1975 }] })
      case '/api/catalog':
        return route.fulfill({ json: { recordings: url.searchParams.get('year') === '1988' ? [kino, second]
          : url.searchParams.get('year') === '1975' ? [queen] : [] } })
      case '/api/playback': {
        const request = route.request().postDataJSON()
        return route.fulfill({ json: { sources: request.excluded_providers.includes('bandcamp') ? [
          { provider: 'rutube', media_type: 'video', embed_url: 'https://rutube.ru/play/embed/fixture', source_url: 'https://rutube.ru/video/fixture' },
        ] : [{ provider: 'bandcamp', media_type: 'audio', embed_url: 'https://bandcamp.com/EmbeddedPlayer/track=123/',
          source_url: 'https://bandcamp.com/fixture' }] } })
      }
      case '/api/research/stream': {
        const era = route.request().postDataJSON() as Era
        runs.push(era)
        const run_id = `run-${era.country_key}-${era.year}`
        const event = { run_id, role: 'historian', elapsed_ms: 10, run_elapsed_ms: 10, call_count: 0 }
        const hasClaims = era.year === 1988
        return route.fulfill({ contentType: 'text/event-stream', body:
          sse('research_started', { ...era, run_id }) +
          sse('agent_started', { ...event, event: 'agent_started', status: 'running' }) +
          sse('agent_finished', { ...event, event: 'agent_finished', status: 'ok' }) +
          sse('research_finished', {
            ...era, run_id, elapsed_ms: 10, status: options.status ?? (hasClaims ? 'ok' : 'empty'), agents: [],
            published_claims: hasClaims ? [{
              role: 'historian', claim_id: 'claim-1', text: 'Проверенная справка о первой записи. '.repeat(options.long ? 140 : 1).trim(),
              recording_id: kino.recording_id, sources: [{ evidence_id: 'E1', source }],
            }] : [], agent_trace: [{ ...event, event: 'agent_finished', status: 'ok' }], context_inspector: hasClaims ? [{
              ...era, role: 'historian', size_bytes: 100, selected_recording_ids: [], selected_evidence_ids: ['E1'],
              excluded: [], materials: [{ evidence_id: 'E1', fragment: 'Фрагмент источника теста', source }],
            }] : [], model_calls: 0, tool_calls: 0, blocked_claims: 0, verified_claims: hasClaims ? 1 : 0,
          }),
        })
      }
      case '/api/research/classical/stream': {
        const { work_id } = route.request().postDataJSON()
        const target = { work_id, run_id: `run-${work_id}`, year: 1801, country_key: null }
        return route.fulfill({ contentType: 'text/event-stream', body:
          sse('research_started', target) +
          sse('research_finished', {
            ...target, status: 'ok', elapsed_ms: 10, agents: [], agent_trace: [], context_inspector: [],
            published_claims: [{ role: 'musicologist', claim_id: 'classical', text: `Справка ${work_id}`, sources: [] }],
          }),
        })
      }
      default:
        return route.abort()
    }
  })
  return runs
}

for (const viewport of [{ width: 1920, height: 1080 }, { width: 1440, height: 900 },
  { width: 1366, height: 768 }, { width: 390, height: 844 }]) {
  test(`layout ${viewport.width}×${viewport.height}`, async ({ page }) => {
    await page.setViewportSize(viewport)
    await fixtures(page)
    await page.goto('/')
    await expect(page.getByRole('heading', { name: 'СССР • 1988' })).toBeVisible()
    await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
    await expect(page.getByText('Экономика', { exact: true })).toBeVisible()
    await expect(page.getByText('Политика', { exact: true })).toBeVisible()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(viewport.width)
    const map = (await page.getByRole('heading', { name: 'СССР • 1988' }).boundingBox())!
    const lab = (await page.getByRole('heading', { name: 'AI Lab' }).boundingBox())!
    if (viewport.width > 1000) expect(lab.x).toBeGreaterThan(map.x + 450)
    else expect(lab.y).toBeGreaterThan(map.y + 250)
  })
}

test('preserves a single player across navigation and switches candidates via the backend', async ({ page }) => {
  const runs = await fixtures(page)
  await page.goto('/')
  const iframe = page.locator('iframe')
  await expect(iframe).toHaveCount(1)
  await iframe.evaluate(node => node.setAttribute('data-persistent', 'true'))
  await page.getByRole('button', { name: 'AI Lab', exact: true }).click()
  await expect(page.getByText('run-RU-1988')).toBeVisible()
  await expect(iframe).toHaveAttribute('data-persistent', 'true')
  await page.getByRole('button', { name: 'Карта', exact: true }).click()
  await expect(iframe).toHaveAttribute('data-persistent', 'true')
  expect(runs).toHaveLength(1)
  await page.getByRole('button', { name: 'Следующий источник' }).click()
  await expect(iframe).toHaveCount(1)
  await expect(iframe).toHaveAttribute('src', /rutube/)
  expect(await iframe.evaluate(node => Math.abs(node.clientWidth / node.clientHeight - 16 / 9))).toBeLessThan(.02)
})

test('tracks results, context and live events without leaking another recording’s history', async ({ page }) => {
  await fixtures(page)
  await page.goto('/')
  await page.getByText('История', { exact: true }).click()
  await expect(page.getByText('Проверенная справка о первой записи.')).toBeVisible()
  await page.getByLabel('Композиция', { exact: true }).selectOption(second.recording_id)
  await expect(page.getByText('Нет подтверждённых сведений о создании этой композиции.')).toBeVisible()
  await expect(page.getByText('Проверенная справка о первой записи.')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Контекст' }).click()
  await page.getByText('Историк', { exact: true }).first().click()
  await expect(page.getByText('Фрагмент источника теста')).toBeVisible()
  await page.getByRole('tab', { name: 'Журнал событий' }).click()
  await page.getByLabel('Агент', { exact: true }).selectOption('historian')
  await expect(page.getByText('Завершение агента · Завершено')).toBeVisible()
  await expect(page.getByText('Начало исследования', { exact: false })).toHaveCount(0)
})

test('commits the keyboard and pointer selections, opens a non-empty random era and keeps classics separate', async ({ page }) => {
  const runs = await fixtures(page)
  await page.goto('/')
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  const slider = page.getByRole('slider', { name: 'Год эпохи' })
  await slider.focus()
  await page.keyboard.down('ArrowRight')
  await page.keyboard.down('ArrowRight')
  await page.keyboard.down('ArrowRight')
  await expect(page.getByRole('heading', { name: 'СССР → Россия • 1991' })).toBeVisible()
  expect(runs).toHaveLength(1)
  await page.keyboard.up('ArrowRight')
  await expect(page.getByText('В каталоге нет композиций этой эпохи')).toBeVisible()
  await expect.poll(() => runs.length).toBe(2)
  const bounds = (await slider.boundingBox())!
  await page.mouse.move(bounds.x + bounds.width * .65, bounds.y + bounds.height / 2)
  await page.mouse.down()
  await page.mouse.move(bounds.x + bounds.width * .8, bounds.y + bounds.height / 2, { steps: 6 })
  expect(runs).toHaveLength(2)
  await page.mouse.up()
  await expect.poll(() => runs.length).toBe(3)
  await page.getByRole('button', { name: 'Случайная эпоха' }).click()
  await expect.poll(() => runs.length).toBe(4)
  expect([1975, 1988]).toContain(runs[3].year)
  await page.getByRole('button', { name: 'Вечная классика' }).click()
  await expect(page.getByRole('heading', { name: 'Вечная классика' })).toBeVisible()
  await page.getByRole('button', { name: /1812 год/ }).click()
  await expect(page.getByText(/Российская империя · 1880/)).toBeVisible()
  await expect(slider).toHaveCount(0)
  expect(runs).toHaveLength(4)
})

test('open cards and tabs keep the map, slider and player stationary while results scroll', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 768 })
  await fixtures(page, { long: true })
  await page.goto('/')
  const map = page.locator('.world')
  const slider = page.getByRole('slider')
  const player = page.locator('iframe')
  await expect(player).toHaveCount(1)
  await player.evaluate(element => element.dataset.testPersistent = 'true')
  const initial = await Promise.all([map.boundingBox(), slider.boundingBox(), player.boundingBox()])
  await page.getByText('История', { exact: true }).click()
  const results = page.getByRole('tabpanel', { name: 'Результаты' })
  expect(await results.evaluate(element => element.scrollHeight - element.clientHeight)).toBeGreaterThan(10)
  await results.evaluate(element => { element.scrollTop = 100 })
  expect(await results.evaluate(element => element.scrollTop)).toBeGreaterThan(0)
  await page.getByRole('tab', { name: 'Контекст' }).click()
  await page.getByRole('tab', { name: 'Журнал событий' }).click()
  await expect(player).toHaveAttribute('data-test-persistent', 'true')
  expect(await Promise.all([map.boundingBox(), slider.boundingBox(), player.boundingBox()])).toEqual(initial)
})

for (const tone of ['ok', 'partial', 'failed']) {
  test(`research status ${tone} has a 4px colour-coded indicator`, async ({ page }) => {
    await fixtures(page, { status: tone })
    await page.goto('/')
    await expect(page.locator('.status-pill')).toHaveClass(new RegExp(`\\b${tone}\\b`))
    await expect(page.getByRole('progressbar')).toHaveCSS('height', '4px')
  })
}

test('classical work selection uses its own stream, results and playable parts', async ({ page }) => {
  const runs = await fixtures(page)
  const classicalRuns: string[] = []
  page.on('request', request => {
    if (request.url().endsWith('/api/research/classical/stream')) classicalRuns.push(request.postDataJSON().work_id)
  })
  await page.goto('/')
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  await page.getByRole('button', { name: 'Вечная классика' }).click()
  await page.getByText('Музыка', { exact: true }).click()
  await expect(page.getByText('Справка moonlight')).toBeVisible()
  await page.getByLabel('Часть произведения').selectOption('2')
  await expect(page.locator('audio')).toHaveAttribute('src', /Moonlight_Sonata_Presto/)
  await page.getByRole('button', { name: /Симфония № 3/ }).click()
  await expect(page.getByText('Справка moonlight')).toHaveCount(0)
  await expect(page.getByText('Справка eroica')).toBeVisible()
  expect(classicalRuns).toEqual(['moonlight', 'eroica'])
  expect(runs).toHaveLength(1)
})
