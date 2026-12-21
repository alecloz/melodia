import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Era, Recording } from '../src/api'

const kino: Recording = { recording_id: 'kino', title: 'Группа крови', artist: 'Кино', release_year: 1988, evidence_ids: [] }
const second: Recording = { ...kino, recording_id: 'other', title: 'Вторая композиция' }
const queen: Recording = { recording_id: 'queen', title: 'Bohemian Rhapsody', artist: 'Queen', release_year: 1975, evidence_ids: [] }
const source = { source_id: 'test-source', title: 'Источник теста', url: 'https://example.test/article' }
const sse = (event: string, value: object) => `event: ${event}\ndata: ${JSON.stringify(value)}\n\n`
const googleSignIn = 'https://accounts.google.com/o/oauth2/v2/auth'

async function mockAccount(page: Page, picture: string | null = null) {
  let signedIn = false
  await page.route('**/api/auth/me', route => route.fulfill({
    json: { user: signedIn ? { name: 'Профиль теста', picture } : null },
  }))
  await page.route('**/api/auth/google/login', route => {
    expect(route.request().method()).toBe('POST')
    return route.fulfill({ json: { authorization_url: googleSignIn } })
  })
  await page.route(googleSignIn, route => {
    signedIn = true
    return route.fulfill({ status: 303, headers: { Location: new URL('/', page.url()).href } })
  })
  await page.route('**/api/auth/logout', route => {
    expect(route.request().method()).toBe('POST')
    signedIn = false
    return route.fulfill({ status: 204 })
  })
}

async function fixtures(page: Page, options: { long?: boolean; status?: string; playbackUnavailable?: boolean } = {}) {
  const runs: (Era & { recording_id?: string })[] = []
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
      case '/api/auth/me':
        return route.fulfill({ json: { user: null } })
      case '/api/catalog/eras':
        return route.fulfill({ json: [{ country_key: 'RU', year: 1988 }, { country_key: 'ENGLAND', year: 1975 }] })
      case '/api/catalog':
        return route.fulfill({ json: { recordings: url.searchParams.get('year') === '1988' ? [kino, second]
          : url.searchParams.get('year') === '1975' ? [queen] : [] } })
      case '/api/playback': {
        const request = route.request().postDataJSON()
        if (options.playbackUnavailable && request.recording_id === kino.recording_id) {
          return route.fulfill({ json: { sources: [] } })
        }
        return route.fulfill({ json: { sources: request.excluded_providers.includes('bandcamp') ? [
          { provider: 'rutube', media_type: 'video', embed_url: 'https://rutube.ru/play/embed/fixture', source_url: 'https://rutube.ru/video/fixture' },
        ] : [{ provider: 'bandcamp', media_type: 'audio', embed_url: 'https://bandcamp.com/EmbeddedPlayer/track=123/',
          source_url: 'https://bandcamp.com/fixture' }] } })
      }
      case '/api/research/stream': {
        const era = route.request().postDataJSON() as Era & { recording_id?: string }
        runs.push(era)
        const run_id = `run-${era.country_key}-${era.year}`
        const event = { run_id, role: 'historian', elapsed_ms: 10, run_elapsed_ms: 10, call_count: 0 }
        const hasClaims = era.year === 1988
        const selected = era.recording_id
        return route.fulfill({ contentType: 'text/event-stream', body:
          sse('research_started', { ...era, run_id }) +
          sse('agent_started', { ...event, event: 'agent_started', status: 'running' }) +
          sse('agent_finished', { ...event, event: 'agent_finished', status: 'ok' }) +
          sse('research_finished', {
            ...era, run_id, elapsed_ms: 10, status: options.status ?? (hasClaims ? 'ok' : 'empty'),
            agents: hasClaims ? [{
              role: 'historian', status: 'ok', task: 'Исследуйте ключевые события.',
              search_queries: ['"СССР" "1988" история'], found_documents: 4, source_count: 1,
              formed_claims: 2, published_claims: 1, blocked_claims: 1,
            }] : [],
            published_claims: hasClaims ? [...(selected !== kino.recording_id ? [] : [{
              role: 'musicologist', claim_id: 'claim-1', text: 'Проверенная справка о первой записи. '.repeat(options.long ? 140 : 1).trim(),
              recording_id: kino.recording_id, music_entity: 'recording', music_category: 'recording_process',
              sources: [{ evidence_id: 'E1', source }],
            }]), {
              role: 'musicologist', claim_id: 'premiere-1', text: 'Премьера песни прошла на фестивале.',
              recording_id: selected ?? kino.recording_id, music_entity: 'composition', music_category: 'premiere',
              sources: [{ evidence_id: 'E1', source }],
            }] : [], agent_trace: [{ ...event, event: 'agent_finished', status: 'ok' }], context_inspector: hasClaims ? [{
              ...era, role: 'historian', size_bytes: 100, selected_recording_ids: [], selected_evidence_ids: ['E1'],
              excluded: [], materials: [{ evidence_id: 'E1', fragment: 'Фрагмент источника теста', source }],
            }] : [], model_calls: 0, tool_calls: 0, blocked_claims: hasClaims ? 1 : 0, verified_claims: hasClaims ? 2 : 0,
            verification_status: hasClaims ? 'ok' : 'empty',
            factchecks: hasClaims ? [
              { ref: 1, role: 'historian', status: 'ok', verdict: 'supported', published_claim_id: 'claim-1',
                cited_evidence_ids: ['E1'], verdict_evidence_ids: ['E1'] },
              { ref: 2, role: 'historian', status: 'ok', verdict: 'insufficient',
                cited_evidence_ids: ['E1'], verdict_evidence_ids: [] },
            ] : [],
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
            published_claims: [
              { role: 'musicologist', claim_id: 'classical', text: `Справка ${work_id}`, sources: [] },
              { role: 'musicologist', claim_id: 'creation', text: `Создание ${work_id}`,
                music_entity: 'classical_work', music_category: 'composition_creation', sources: [] },
              { role: 'musicologist', claim_id: 'premiere', text: `Премьера ${work_id}`,
                music_entity: 'classical_work', music_category: 'premiere', sources: [] },
            ],
          }),
        })
      }
      default:
        return route.abort()
    }
  })
  return runs
}

test('shows the Google profile after sign-in and keeps the catalog open on sign-out', async ({ page }) => {
  await fixtures(page)
  const picture = 'https://lh3.googleusercontent.com/fixture'
  await page.route(picture, route => route.fulfill({
    contentType: 'image/gif',
    body: Buffer.from('R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7', 'base64'),
  }))
  await mockAccount(page, picture)
  await page.goto('/')
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
  await expect(page.getByLabel('Профиль: Профиль теста')).toHaveCount(0)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  const profile = page.getByLabel('Профиль: Профиль теста')
  await expect(profile).toBeVisible()
  await expect(profile.locator('img')).toHaveAttribute('src', picture)
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
  await page.reload()
  await expect(profile).toBeVisible()
  await profile.click()
  await expect(page.getByRole('button', { name: 'Выйти' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('button', { name: 'Выйти' })).toBeHidden()
  await profile.click()
  await page.getByRole('button', { name: 'Выйти' }).click()
  await expect(page.getByRole('button', { name: 'Войти', exact: true })).toBeFocused()
  await expect(profile).toHaveCount(0)
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
  await page.reload()
  await expect(profile).toHaveCount(0)
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(profile).toBeVisible()
})

test('shows a cancelled sign-in alongside the guest catalog', async ({ page }) => {
  await fixtures(page)
  await page.goto('/?auth=denied')
  await expect(page.getByText('Вы отменили вход через Google.')).toBeVisible()
  await expect(page).toHaveURL('/')
  await expect(page.getByRole('button', { name: 'Войти', exact: true })).toBeVisible()
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
})

test('one click sequence starts one OAuth attempt and a failed callback allows a fresh login', async ({ page, baseURL }) => {
  await fixtures(page)
  await mockAccount(page)
  let starts = 0
  let release: () => void = () => {}
  const firstPost = new Promise<void>(resolve => { release = resolve })
  await page.route(new URL('/', baseURL).href, async route => {
    const response = await route.fetch()
    await route.fulfill({ response, headers: { ...response.headers(), 'Referrer-Policy': 'no-referrer' } })
  })
  await page.route('**/api/auth/google/login', async route => {
    starts += 1
    expect((await route.request().allHeaders()).origin).toBe(new URL(baseURL!).origin)
    if (starts === 1) await firstPost
    await route.fulfill({ json: { authorization_url: googleSignIn } })
  })
  await page.route(googleSignIn, async route => {
    if (starts > 1) return route.fallback()
    return route.fulfill({ status: 303, headers: { Location: new URL('/?auth=failed', baseURL).href } })
  })
  await page.goto('/')
  const login = page.getByRole('button', { name: 'Войти', exact: true })
  try {
    await login.evaluate(button => {
      button.dispatchEvent(new MouseEvent('click', { bubbles: true }))
      button.dispatchEvent(new MouseEvent('click', { bubbles: true }))
    })
    await expect(login).toBeDisabled()
    await expect.poll(() => starts).toBe(1)
  } finally {
    release()
  }
  await expect(page.getByText('Не удалось войти через Google. Попробуйте ещё раз.')).toBeVisible()
  expect(starts).toBe(1)
  await login.click()
  await expect(page.getByLabel('Профиль: Профиль теста')).toBeVisible()
  expect(starts).toBe(2)
})

test('OAuth navigation and reload abort active streams while in-place logout keeps the current run', async ({ page }) => {
  await fixtures(page)
  await mockAccount(page)
  await page.addInitScript(() => {
    const realFetch = window.fetch
    window.fetch = (input, init) => {
      if (input !== '/api/research/stream') return realFetch(input, init)
      const increment = (key: string) => sessionStorage.setItem(key, String(Number(sessionStorage.getItem(key)) + 1))
      increment('test-research-starts')
      const tabKey = new Headers(init?.headers).get('X-Melodia-Research-Client')
      const originalKey = sessionStorage.getItem('test-research-key')
      if (!originalKey && tabKey) sessionStorage.setItem('test-research-key', tabKey)
      else if (originalKey !== tabKey) sessionStorage.setItem('test-research-key-changed', 'true')
      const signal = init?.signal
      return Promise.resolve(new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(
            'event: research_started\ndata: {"run_id":"fixture","country_key":"RU","year":1988}\n\n',
          ))
          signal?.addEventListener('abort', () => {
            increment('test-research-aborts')
            controller.error(signal.reason)
          }, { once: true })
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  })
  const count = (kind: 'starts' | 'aborts') => page.evaluate(
    key => Number(sessionStorage.getItem(`test-research-${key}`)), kind,
  )
  await page.goto('/')
  await expect.poll(() => count('starts')).toBe(1)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  const profile = page.getByLabel('Профиль: Профиль теста')
  await expect(profile).toBeVisible()
  await expect.poll(() => count('starts')).toBe(2)
  expect(await count('aborts')).toBe(1)
  await profile.click()
  await page.getByRole('button', { name: 'Выйти' }).click()
  await expect(page.getByRole('button', { name: 'Войти', exact: true })).toBeVisible()
  expect(await count('starts')).toBe(2)
  expect(await count('aborts')).toBe(1)
  await page.reload()
  await expect.poll(() => count('starts')).toBe(3)
  expect(await count('aborts')).toBe(2)
  expect(await page.evaluate(() => sessionStorage.getItem('test-research-key-changed'))).toBeNull()
  await expect(page.getByText('Группа крови', { exact: true })).toBeVisible()
})

test('a guest research run retries a busy slot with a bound and can be restarted manually', async ({ page }) => {
  const runs = await fixtures(page)
  let attempts = 0
  await page.clock.install()
  await page.route('**/api/research/stream', route => {
    attempts += 1
    if (attempts === 5 || attempts === 7) return route.fallback()
    return route.fulfill({
      status: 429,
      headers: { 'Retry-After': '2' },
      json: { error: { status: 429, code: 'RESEARCH_LIMIT' } },
    })
  })
  await page.goto('/')
  await expect(page.getByText('Ожидание слота')).toBeVisible()
  expect(attempts).toBe(1)
  for (const [index, delay] of [2000, 4000, 8000].entries()) {
    const response = page.waitForResponse(item => item.url().endsWith('/api/research/stream') && item.status() === 429)
    await page.clock.runFor(delay + 100)
    await (await response).finished()
    await expect.poll(() => attempts).toBe(index + 2)
  }
  const retry = page.getByRole('button', { name: 'Повторить исследование' })
  await expect(retry).toBeVisible()
  await page.clock.runFor(30_000)
  expect(attempts).toBe(4)
  expect(runs).toHaveLength(0)
  await retry.click()
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  expect(runs).toHaveLength(1)

  await page.reload()
  await expect(page.getByText('Ожидание слота')).toBeVisible()
  expect(attempts).toBe(6)
  await page.clock.runFor(2100)
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  expect(attempts).toBe(7)
  expect(runs).toHaveLength(2)
})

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

test('requires advancing playback and handles YouTube 150 with a provider fallback', async ({ page }) => {
  await fixtures(page)
  await page.addInitScript(() => {
    class TestPlayer {
      time = 0
      destroy() {}
      getCurrentTime() { return this.time }
      constructor(_frame: HTMLIFrameElement, { events }: {
        events: {
          onReady: () => void
          onStateChange: (event: { data: number; target: TestPlayer }) => void
          onError: (event: { data: number }) => void
        }
      }) {
        window.addEventListener('test-youtube-play', () => events.onStateChange({ data: 1, target: this }))
        window.addEventListener('test-youtube-advance', () => { this.time = 1 })
        window.addEventListener('test-youtube-error', () => events.onError({ data: 150 }))
        events.onReady()
        document.documentElement.dataset.youtubeReady = 'true'
      }
    }
    Object.assign(window, { YT: { Player: TestPlayer } })
  })
  await page.route('https://www.youtube.com/**', route =>
    route.fulfill({ contentType: 'text/html', body: 'Test video embed' }))
  const exclusions: string[][] = []
  await page.route('**/api/playback', route => {
    const excluded = route.request().postDataJSON().excluded_providers
    exclusions.push(excluded)
    return route.fulfill({ json: { search_available: true, sources: excluded.length ? [{
      provider: 'rutube', media_type: 'video', verification: 'embed_confirmed',
      embed_url: 'https://rutube.ru/play/embed/fixture', source_url: 'https://rutube.ru/video/fixture',
    }] : [{
      provider: 'youtube', media_type: 'video', verification: 'source_found',
      embed_url: 'https://www.youtube.com/embed/fixture', source_url: 'https://www.youtube.com/watch?v=fixture',
    }] } })
  })
  await page.goto('/')
  await expect(page.locator('html')).toHaveAttribute('data-youtube-ready', 'true')
  const status = page.locator('.network-note')
  await expect(status).toContainText('Источник найден. Запуск ещё не подтверждён.')
  await page.evaluate(() => { window.dispatchEvent(new Event('test-youtube-play')) })
  await expect(status).toContainText('Запуск ещё не подтверждён.')
  await page.evaluate(() => { window.dispatchEvent(new Event('test-youtube-advance')) })
  await expect(status).toContainText('Запуск в этом плеере подтверждён.')
  await page.evaluate(() => { window.dispatchEvent(new Event('test-youtube-error')) })
  await expect(page.locator('iframe')).toHaveAttribute('src', /rutube/)
  await expect(status).toContainText('Встраивание проверено. Запуск ещё не подтверждён.')
  await expect(status).toContainText('YouTube запретил встраивание этой записи (101/150).')
  const rutube = page.frameLocator('iframe').locator('body')
  await rutube.evaluate(() => {
    const origin = new URL(document.referrer).origin
    parent.postMessage({ type: 'player:changeState', data: { state: 'playing' } }, origin)
    parent.postMessage({ type: 'player:adStart' }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 0 } }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 2 } }, origin)
  })
  await expect(status).toContainText('Запуск ещё не подтверждён.')
  await rutube.evaluate(() => {
    const origin = new URL(document.referrer).origin
    parent.postMessage({ type: 'player:adEnd' }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 0 } }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 1 } }, origin)
  })
  await expect(status).toContainText('Запуск в этом плеере подтверждён.')
  await rutube.evaluate(() => {
    parent.postMessage({ type: 'player:error' }, new URL(document.referrer).origin)
  })
  await expect(page.getByText('Нет доступной записи для воспроизведения')).toBeVisible()
  await expect(status).toContainText('RUTUBE сообщил об ошибке плеера.')
  expect(exclusions).toEqual([[], ['youtube'], ['youtube', 'rutube']])
})

test('tries all saved URLs without requesting another provider search', async ({ page }) => {
  await fixtures(page)
  const tracks = ['111', '222']
  let requests = 0
  await page.route('**/api/playback', route => {
    requests++
    return route.fulfill({ json: { search_available: false, sources: tracks.map(track => ({
      provider: 'bandcamp', media_type: 'audio', verification: 'playback_verified',
      embed_url: `https://bandcamp.com/EmbeddedPlayer/track=${track}/`, source_url: 'https://bandcamp.com/fixture',
    })) } })
  })
  await page.goto('/')
  const frame = page.locator('iframe')
  await expect(frame).toHaveAttribute('src', /track=111/)
  await expect(page.locator('.network-note')).toContainText('Запуск проверен ранее.')
  const next = page.getByRole('button', { name: 'Следующий источник' })
  await next.click()
  await expect(frame).toHaveAttribute('src', /track=222/)
  await next.click()
  await expect(page.getByText('Нет доступной записи для воспроизведения')).toBeVisible()
  expect(requests).toBe(1)
})

test('tracks results, context and live events without leaking another recording’s history', async ({ page }) => {
  const runs = await fixtures(page)
  await page.goto('/')
  await page.getByText('История', { exact: true }).click()
  await page.getByText('Музыка', { exact: true }).click()
  const results = page.getByRole('tabpanel', { name: 'Результаты' })
  const creation = results.locator('.song-history')
  await expect(creation.getByText('Проверенная справка о первой записи.')).toBeVisible()
  await expect(results.getByText('Проверенная справка о первой записи.')).toHaveCount(1)
  await expect(results.getByText('Премьера песни прошла на фестивале.')).toBeVisible()
  await expect(creation.getByText('Премьера песни прошла на фестивале.')).toHaveCount(0)
  expect(runs).toHaveLength(1)
  expect(runs[0].recording_id).toBe(kino.recording_id)
  await expect(page.getByText('1 из 2', { exact: true })).toBeVisible()
  await page.getByLabel('Композиция', { exact: true }).selectOption(second.recording_id)
  await expect(page.getByText('2 из 2', { exact: true })).toBeVisible()
  await expect(page.getByText('Нет подтверждённых сведений о создании этой композиции.')).toBeVisible()
  await expect(results.getByText('Премьера песни прошла на фестивале.')).toBeVisible()
  expect(runs[1]).toMatchObject({ recording_id: second.recording_id })
  await expect(results.getByText('Проверенная справка о первой записи.')).toHaveCount(0)
  await page.getByRole('tab', { name: 'Контекст' }).click()
  await page.getByText('Историк', { exact: true }).first().click()
  await expect(page.getByText('Фрагмент источника теста')).toBeHidden()
  await expect(page.getByText('Найдено в поиске').filter({ visible: true }).locator('..')).toHaveText('Найдено в поиске4')
  await page.getByText('Поисковые запросы', { exact: true }).filter({ visible: true }).click()
  await expect(page.getByText('"СССР" "1988" история', { exact: true })).toBeVisible()
  await page.getByText('Свидетельства', { exact: true }).filter({ visible: true }).click()
  await expect(page.getByText('Фрагмент источника теста')).toBeVisible()
  await page.getByText('Результаты фактчекинга', { exact: true }).filter({ visible: true }).click()
  await expect(page.getByText('Тезис 2 · Недостаточно данных')).toBeVisible()
  await page.getByRole('tab', { name: 'Журнал событий' }).click()
  await page.getByLabel('Агент', { exact: true }).selectOption('historian')
  await expect(page.getByText('Завершение агента · Завершено')).toBeVisible()
  await expect(page.getByText('Начало исследования', { exact: false })).toHaveCount(0)
})

test('switches tracks explicitly after playback is exhausted and aborts the previous research', async ({ page }) => {
  const runs = await fixtures(page, { playbackUnavailable: true })
  await page.addInitScript(recordingId => {
    const fetchResource = window.fetch
    window.fetch = (input, init) => {
      if (input !== '/api/research/stream' || JSON.parse(String(init?.body)).recording_id !== recordingId) {
        return fetchResource(input, init)
      }
      sessionStorage.setItem('test-first-recording-started', 'true')
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          sessionStorage.setItem('test-first-recording-aborted', 'true')
          reject(init.signal?.reason)
        }, { once: true })
      })
    }
  }, kino.recording_id)
  await page.goto('/')
  await expect(page.getByText('Нет доступной записи для воспроизведения')).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('test-first-recording-started'))).toBe('true')
  await page.getByRole('button', { name: 'Следующая композиция' }).click()
  await expect(page.getByText('2 из 2', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'СССР • 1988' })).toBeVisible()
  await expect(page.locator('iframe')).toHaveAttribute('src', /bandcamp/)
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('test-first-recording-aborted'))).toBe('true')
  expect(runs).toEqual([{ country_key: 'RU', year: 1988, recording_id: second.recording_id }])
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
    if (tone === 'partial') {
      await expect(page.getByText('Без подтверждённых результатов · История, Культура, Экономика, Политика')).toBeVisible()
    }
  })
}

test('cancelling a running research aborts its stream and records the cancellation', async ({ page }) => {
  await fixtures(page)
  await page.addInitScript(() => {
    const fetchResource = window.fetch
    window.fetch = (input, init) => {
      if (input !== '/api/research/stream') return fetchResource(input, init)
      return new Promise((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          sessionStorage.setItem('test-cancelled', 'true')
          reject(init.signal?.reason)
        }, { once: true })
      })
    }
  })
  await page.goto('/')
  await page.getByRole('button', { name: 'Отменить исследование' }).click()
  await expect(page.locator('.status-pill')).toHaveText('Исследование отменено')
  expect(await page.evaluate(() => sessionStorage.getItem('test-cancelled'))).toBe('true')
  await page.getByRole('tab', { name: 'Журнал событий' }).click()
  await expect(page.getByText('Отмена исследования · Исследование отменено')).toBeVisible()
})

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
  await page.getByText('История', { exact: true }).click()
  await expect(page.locator('.song-history').getByText('Создание moonlight')).toBeVisible()
  await expect(page.getByText('Премьера moonlight')).toBeVisible()
  await expect(page.getByText('Премьера moonlight')).toHaveCount(1)
  await page.getByLabel('Часть произведения').selectOption('2')
  await expect(page.locator('audio')).toHaveAttribute('src', /Moonlight_Sonata_Presto/)
  await page.getByRole('button', { name: /Симфония № 3/ }).click()
  await expect(page.getByText('Справка moonlight')).toHaveCount(0)
  await expect(page.getByText('Справка eroica')).toBeVisible()
  await expect(page.locator('.song-history').getByText('Создание eroica')).toBeVisible()
  await expect(page.locator('.song-history').getByText('Премьера eroica')).toHaveCount(0)
  await expect(page.getByText('Премьера eroica')).toBeVisible()
  expect(classicalRuns).toEqual(['moonlight', 'eroica'])
  expect(runs).toHaveLength(1)
})
