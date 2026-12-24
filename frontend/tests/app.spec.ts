import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import type { Era, Narrative, Recording, ResearchPart, Role } from '../src/api'

const kino: Recording = { recording_id: 'kino', title: 'Группа крови', artist: 'Кино', release_year: 1988, evidence_ids: [] }
const second: Recording = { ...kino, recording_id: 'other', title: 'Вторая композиция' }
const police: Recording = { recording_id: 'police', title: "Don't Stand So Close to Me", artist: 'The Police', release_year: 1980, evidence_ids: [] }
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

type EraSelection = Era & { recording_id?: string; part?: ResearchPart; force_refresh?: boolean }

const startResearch = (page: Page) => page.getByRole('button', { name: 'Исследовать эпоху', exact: true })
const recordingPicker = (page: Page) => page.getByRole('combobox', { name: 'Композиция', exact: true })
const selectRecording = async (page: Page, recording: Recording) => {
  await recordingPicker(page).click()
  await page.getByRole('option', { name: recording.artist + ' — ' + recording.title, exact: true }).click()
}
const report = (page: Page, title: string) => page.locator('.result-card').filter({
  has: page.getByText(title, { exact: true }),
})
async function openReport(page: Page, title: string) {
  const card = report(page, title)
  if (await card.getAttribute('open') === null) await card.locator('summary').click()
  return card
}
const sourceStatus = (page: Page) => page.locator('.network-note')
const firstEmbed = 'https://zvuk.com/embed/track?id=123'
const secondEmbed = 'https://music.yandex.ru/iframe/track/456/789'
const epochRoles: Role[] = ['historian', 'cultural_expert', 'economist', 'political_scientist']
const epochText = 'Проверенное событие эпохи.'
const firstMusic = 'Проверенная справка о первой записи.'
const secondMusic = 'Премьера песни прошла на фестивале.'
const reviewed = (role: Role, text: string, recording_id?: string): Narrative => ({
  role, text, recording_id, review_status: 'model_reviewed', sources: [], origin: 'fresh',
})
const musicReport = (id: string, creation: string, composition: string) =>
  reviewed('musicologist', '## Композиция\n' + composition + '\n## История создания\n' + creation, id)

test.beforeEach(async ({ page, baseURL }) => {
  const origin = new URL(baseURL!).origin
  // Each test provides its own API and provider routes. Unmatched external requests stay offline.
  await page.route('**/*', route =>
    new URL(route.request().url()).origin === origin ? route.continue() : route.abort())
})

async function fixtures(page: Page, options: { playbackUnavailable?: boolean; pauseMusic?: Promise<void> } = {}) {
  const runs: EraSelection[] = []
  const epochs = new Set<string>()
  const recordings = new Map<string, Narrative>()
  const scope = (era: Era) => era.country_key + '-' + era.year
  const key = (era: EraSelection) => scope(era) + '-' + era.recording_id
  const epochReports = () => epochRoles.map(role => reviewed(role,
    role === 'historian' ? epochText : 'Рассказ об эпохе · ' + role))
  const cacheInfo = (epoch: boolean, music: boolean, selected?: string, snapshot_only = false) => ({
    epoch: epoch ? 'hit' : 'miss',
    music: selected ? (music ? 'hit' : 'miss') : 'not_requested',
    avoided_agents: (epoch ? 4 : 0) + (music ? 1 : 0),
    planned_roles: [], ready_roles: [...(epoch ? epochRoles : []), ...(music ? ['musicologist'] : [])],
    snapshot_only,
  })
  for (const host of ['zvuk.com', 'music.yandex.ru']) {
    await page.route('https://' + host + '/**', route =>
      route.fulfill({ contentType: 'text/html', body: 'Test audio embed' }))
  }
  await page.route('https://rutube.ru/**', route => route.fulfill({
    contentType: 'text/html',
    body: "Test Rutube embed<script>parent.postMessage({type:'player:ready'}, new URL(document.referrer).origin)</script>",
  }))
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url())
    switch (url.pathname) {
      case '/api/health':
        return route.fulfill({ json: { status: 'ok' } })
      case '/api/auth/me':
        return route.fulfill({ json: { user: null } })
      case '/api/favorites':
        return route.fulfill({ json: { favorites: [] } })
      case '/api/catalog/eras':
        return route.fulfill({ json: [{ country_key: 'RU', year: 1988 }, { country_key: 'ENGLAND', year: 1980 }] })
      case '/api/catalog': {
        const era = url.searchParams.get('country_key') + '-' + url.searchParams.get('year')
        return route.fulfill({ json: { recordings: era === 'RU-1988' ? [kino, second]
          : era === 'ENGLAND-1980' ? [police] : [] } })
      }
      case '/api/playback': {
        const request = route.request().postDataJSON()
        if (options.playbackUnavailable && request.recording_id === kino.recording_id) {
          return route.fulfill({ json: { sources: [] } })
        }
        return route.fulfill({ json: { sources: request.failed_embeds?.includes(firstEmbed) ? [
          { provider: 'yandex', media_type: 'audio', embed_url: secondEmbed, source_url: 'https://music.yandex.ru/album/456/track/789' },
        ] : [{ provider: 'zvuk', media_type: 'audio', embed_url: firstEmbed, source_url: 'https://zvuk.com/track/123' }] } })
      }
      case '/api/research/context': {
        expect(route.request().method()).toBe('POST')

        const era = route.request().postDataJSON() as EraSelection
        const hasEpoch = epochs.has(scope(era))
        const music = recordings.get(key(era))

        const narratives = [
          ...(hasEpoch ? epochReports() : []),
          ...(music ? [music] : []),
        ].map(item => ({ ...item, origin: 'cache' }))

        return route.fulfill({
          json: {
            ...era,
            run_id: 'snapshot-' + key(era),
            status: !narratives.length
              ? 'empty'
              : hasEpoch && (!era.recording_id || music)
                ? 'ok'
                : 'partial',
            verification_status: narratives.length ? 'ok' : 'empty',
            elapsed_ms: 0,
            context_cache: cacheInfo(
              hasEpoch,
              !!music,
              era.recording_id,
              true,
            ),
            narratives,
            published_claims: [],
            factchecks: [],
            agents: narratives.map(({ role }) => ({
              role,
              origin: 'cache',
              status: 'ok',
              model_calls: 0,
              tool_calls: 0,
            })),
            agent_trace: [],
            context_inspector: [],
            model_calls: 0,
            tool_calls: 0,
            blocked_claims: 0,
          },
        })
      }
      case '/api/research/stream': {
        const era = route.request().postDataJSON() as EraSelection
        const run_id = 'run-' + (runs.push(era))
        const previousEpoch = epochs.has(scope(era)) && !era.force_refresh
        const previousMusic = era.force_refresh ? undefined : recordings.get(key(era))
        const selected = era.recording_id
        const active: Role[] = [...(!previousEpoch && era.part !== 'music' ? epochRoles : []),
          ...(selected && !previousMusic ? ['musicologist' as const] : [])]
        if (era.part === 'music') await options.pauseMusic

        const music = selected ? previousMusic ?? (selected === kino.recording_id
          ? musicReport(selected, firstMusic, 'Описание звучания первой композиции.')
          : musicReport(selected, 'История создания второй композиции.', secondMusic)) : undefined
        const epoch = epochReports()
        const narratives = [
          ...epoch.map(item => ({ ...item, origin: previousEpoch ? 'cache' : 'fresh' })),
          ...(music ? [{ ...music, origin: previousMusic ? 'cache' : 'fresh' }] : []),
        ]
        if (era.part !== 'music') epochs.add(scope(era))
        if (music) recordings.set(key(era), music)

        const event = { run_id, elapsed_ms: 10, run_elapsed_ms: 10, call_count: 1 }
        const events = [
          ...(previousEpoch ? [{ ...event, event: 'cache_hit', cache_scope: 'epoch', status: 'hit' }] : []),
          ...active.flatMap(role => [
            { ...event, role, event: 'agent_started', status: 'running' },
            { ...event, role, event: 'model_started', status: 'running' },
            { ...event, role, event: 'model_finished', status: 'ok' },
            { ...event, role: 'factchecker', category_role: role, event: 'verification_finished', status: 'model_reviewed' },
            { ...event, role, event: 'category_processed', status: 'ok', narrative: narratives.find(item => item.role === role) },
          ]),
        ]
        const result = {
          ...era, run_id, status: 'ok', elapsed_ms: 10, verification_status: 'ok',
          context_cache: { ...cacheInfo(previousEpoch, !!previousMusic, selected), planned_roles: active,
            ready_roles: narratives.map(narrative => narrative.role) },
          narratives, published_claims: [], factchecks: [], agent_trace: events,
          agents: narratives.map(({ role, origin }) => ({
            role, origin: origin === 'cache' ? 'cache' : 'research', status: 'ok',
            model_calls: active.includes(role) ? 1 : 0, tool_calls: 0,
          })),
          context_inspector: active.includes('historian') ? [{
            ...era, recording_id: null, role: 'factchecker', checked_claim_role: 'historian',
            size_bytes: 100, selected_recording_ids: [], selected_evidence_ids: [], excluded: [], materials: [],
            original_narrative: epochText, reviewed_narrative: epochText, review_status: 'model_reviewed',
            judge_messages: [{ role: 'user', content: 'Контекст исследования:\n' + JSON.stringify({
              country_key: era.country_key, country: 'СССР', year: era.year,
            }) + '\n\nРассказ для проверки:\n' + epochText }],
          }] : [],
          model_calls: active.length * 2, tool_calls: 0, blocked_claims: 0,
        }
        return route.fulfill({ contentType: 'text/event-stream', body:
          sse('research_started', { ...era, run_id }) +
          events.map(event => sse(event.event, event)).join('') +
          sse('research_finished', result),
        })
      }
      case '/api/research/classical/stream': {
        const { work_id } = route.request().postDataJSON()
        const target = { work_id, run_id: 'run-' + work_id, year: work_id === 'eroica' ? 1804 : 1801, country_key: null }
        const narrative = { ...musicReport(work_id, 'Создание ' + work_id,
          'Справка ' + work_id + '\nПремьера ' + work_id), recording_id: null }
        return route.fulfill({ contentType: 'text/event-stream', body:
          sse('research_started', target) +
          sse('research_finished', {
            ...target, status: 'ok', verification_status: 'ok', elapsed_ms: 10,
            agents: [], agent_trace: [], context_inspector: [], narratives: [narrative], published_claims: [],
            model_calls: 2, tool_calls: 0, blocked_claims: 0,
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
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
  await expect(page.getByLabel('Профиль: Профиль теста')).toHaveCount(0)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  const profile = page.getByLabel('Профиль: Профиль теста')
  await expect(profile).toBeVisible()
  await expect(profile.locator('img')).toHaveAttribute('src', picture)
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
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
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
  await page.reload()
  await expect(profile).toHaveCount(0)
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  await expect(profile).toBeVisible()
})

test('shows a cancelled sign-in alongside the guest catalog', async ({ page }) => {
  await fixtures(page)
  await page.goto('/?auth=denied')
  await expect(page.getByText('Вы отменили вход через Google.')).toBeVisible()
  await expect(page).toHaveURL('/')
  await expect(page.getByRole('button', { name: 'Войти', exact: true })).toBeVisible()
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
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

test('OAuth navigation, reload and logout abort research from the previous session', async ({ page }) => {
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
      const target = { run_id: 'fixture', ...JSON.parse(String(init?.body)) }
      return Promise.resolve(new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode(
            'event: research_started\ndata: ' + JSON.stringify(target) + '\n\n',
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
  await page.getByRole('button', { name: 'Исследовать эпоху', exact: true }).click()
  await expect.poll(() => count('starts')).toBe(1)
  await page.getByRole('button', { name: 'Войти', exact: true }).click()
  const profile = page.getByLabel('Профиль: Профиль теста')
  await expect(profile).toBeVisible()
  expect(await count('starts')).toBe(1)
  await page.getByRole('button', { name: 'Исследовать эпоху', exact: true }).click()
  await expect.poll(() => count('starts')).toBe(2)
  expect(await count('aborts')).toBe(1)
  await profile.click()
  await page.getByRole('button', { name: 'Выйти' }).click()
  await expect(page.getByRole('button', { name: 'Войти', exact: true })).toBeVisible()
  expect(await count('starts')).toBe(2)
  await expect.poll(() => count('aborts')).toBe(2)
  await page.reload()
  await expect(page.getByRole('button', { name: 'Исследовать эпоху', exact: true })).toBeVisible()
  expect(await count('starts')).toBe(2)
  expect(await count('aborts')).toBe(2)
  expect(await page.evaluate(() => sessionStorage.getItem('test-research-key-changed'))).toBeNull()
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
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
  await page.getByRole('button', { name: 'Исследовать эпоху', exact: true }).click()
  await expect(page.getByText('Ожидание слота')).toBeVisible()
  expect(attempts).toBe(1)
  for (const [index, delay] of [2000, 4000, 8000].entries()) {
    const response = page.waitForResponse(item => item.url().endsWith('/api/research/stream') && item.status() === 429)
    await page.clock.runFor(delay + 100)
    await (await response).finished()
    await expect.poll(() => attempts).toBe(index + 2)
  }
  const retry = page.getByRole('button', { name: 'Исследовать эпоху' })
  await expect(retry).toBeVisible()
  await page.clock.runFor(30_000)
  expect(attempts).toBe(4)
  expect(runs).toHaveLength(0)
  await retry.click()
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  expect(runs).toHaveLength(1)

  await page.reload()
  await page.getByRole('button', { name: 'Исследовать эпоху', exact: true }).click()
  await expect(page.getByText('Ожидание слота')).toBeVisible()
  expect(attempts).toBe(6)
  await page.clock.runFor(2100)
  await expect(page.getByText('Исследование завершено')).toBeVisible()
  expect(attempts).toBe(7)
  expect(runs).toHaveLength(2)
})

test('layout 1920×1080', async ({ page }) => {
  const viewport = { width: 1920, height: 1080 }
  await page.setViewportSize(viewport)
  await fixtures(page)
  await page.goto('/')
  const map = page.getByRole('heading', { name: 'СССР • 1988' })
  const player = page.getByRole('region', { name: 'Медиаплеер' })
  const economy = page.getByText('Экономика', { exact: true })
  await expect(map).toBeVisible()
  await expect(player.getByText('Кино — Группа крови', { exact: true })).toBeVisible()
  await expect(economy).toBeVisible()
  await expect(page.getByText('Политика', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(viewport.width)
  expect((await player.boundingBox())!.x).toBeGreaterThan((await map.boundingBox())!.x)
  expect((await economy.boundingBox())!.x).toBeGreaterThan((await map.boundingBox())!.x + 450)
})

test('requires advancing playback and handles YouTube 150 with a provider fallback', async ({ page }) => {
  await fixtures(page)
  await page.clock.install()
  await page.addInitScript(() => {
    class TestPlayer {
      time = 0
      listeners: [string, () => void][] = []
      destroy() {
        for (const [type, listener] of this.listeners) window.removeEventListener(type, listener)
      }
      getCurrentTime() { return this.time }
      constructor(_frame: HTMLIFrameElement, { events }: {
        events: {
          onReady: () => void
          onStateChange: (event: { data: number; target: TestPlayer }) => void
          onError: (event: { data: number }) => void
        }
      }) {
        this.listeners = [
          ['test-youtube-play', () => events.onStateChange({ data: 1, target: this })],
          ['test-youtube-advance', () => { this.time = 1 }],
          ['test-youtube-error', () => events.onError({ data: 150 })],
        ]
        for (const [type, listener] of this.listeners) window.addEventListener(type, listener)
        events.onReady()
        const html = document.documentElement
        html.dataset.youtubeReady = String(Number(html.dataset.youtubeReady ?? 0) + 1)
      }
    }
    Object.assign(window, { YT: { Player: TestPlayer } })
    window.addEventListener('message', event => {
      if (event.origin === 'https://rutube.ru' && event.data?.type === 'fixture:checkpoint') {
        document.documentElement.dataset.rutubeCheckpoint = event.data.value
      }
    })
  })
  await page.route('https://www.youtube.com/**', route =>
    route.fulfill({ contentType: 'text/html', body: 'Test video embed' }))
  const youtubeUrl = 'https://www.youtube.com/embed/testVideo01'
  const rutubeUrl = 'https://rutube.ru/play/embed/fixture'
  const failedUrls: string[][] = []
  await page.route('**/api/playback', route => {
    const { failed_embeds } = route.request().postDataJSON() as { failed_embeds: string[] }
    failedUrls.push(failed_embeds)
    return route.fulfill({ json: { search_available: true, sources: failed_embeds.includes(rutubeUrl) ? []
      : failed_embeds.includes(youtubeUrl) ? [{
        provider: 'rutube', media_type: 'video', verification: 'embed_confirmed',
        embed_url: rutubeUrl, source_url: 'https://rutube.ru/video/fixture',
      }] : [{
        provider: 'youtube', media_type: 'video', verification: 'embed_confirmed',
        embed_url: youtubeUrl, source_url: 'https://www.youtube.com/watch?v=testVideo01',
      }] } })
  })
  const html = page.locator('html')
  const iframe = page.locator('iframe')
  const status = sourceStatus(page)
  await page.goto('/')
  await expect(html).toHaveAttribute('data-youtube-ready', '1')
  await expect(status).toContainText('Встраивание проверено.')
  await page.evaluate(() => window.dispatchEvent(new Event('test-youtube-play')))
  await page.clock.runFor(300)
  await expect(status).toContainText('Встраивание проверено.')
  await page.evaluate(() => window.dispatchEvent(new Event('test-youtube-advance')))
  await page.clock.runFor(300)
  await expect(status).not.toContainText('Встраивание проверено.')

  await page.evaluate(() => window.dispatchEvent(new Event('test-youtube-error')))
  await expect(status).toContainText('Повторная загрузка плеера')
  await expect(html).toHaveAttribute('data-youtube-ready', '2')
  await expect(iframe).toHaveAttribute('src', /youtube/)
  expect(failedUrls).toEqual([[]])
  await page.evaluate(() => window.dispatchEvent(new Event('test-youtube-error')))
  await expect(iframe).toHaveAttribute('src', /rutube/)
  await expect(status).toContainText('Встраивание проверено.')
  await expect(status).toContainText('Владелец запретил встраивание видео (150).')

  const rutube = page.frameLocator('iframe').locator('body')
  await expect(rutube).toHaveText('Test Rutube embed')
  await rutube.evaluate(() => {
    const origin = new URL(document.referrer).origin
    parent.postMessage({ type: 'player:changeState', data: { state: 'playing' } }, origin)
    parent.postMessage({ type: 'player:adStart' }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 0 } }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 2 } }, origin)
    parent.postMessage({ type: 'fixture:checkpoint', value: 'ad' }, origin)
  })
  await expect(html).toHaveAttribute('data-rutube-checkpoint', 'ad')
  await expect(status).toContainText('Встраивание проверено.')
  await rutube.evaluate(() => {
    const origin = new URL(document.referrer).origin
    parent.postMessage({ type: 'player:adEnd' }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 0 } }, origin)
    parent.postMessage({ type: 'player:currentTime', data: { time: 1 } }, origin)
  })
  await expect(status).not.toContainText('Встраивание проверено.')
  const failRutube = () => rutube.evaluate(() => {
    parent.postMessage({ type: 'player:error' }, new URL(document.referrer).origin)
  })
  const reload = page.waitForRequest(request => request.url() === rutubeUrl)
  await failRutube()
  await reload
  await expect(status).toContainText('Повторная загрузка плеера')
  await expect(rutube).toHaveText('Test Rutube embed')
  await failRutube()
  await expect(page.getByText('Доступные источники исчерпаны')).toBeVisible()
  await expect(recordingPicker(page)).toHaveText('Кино — Группа крови')
  await expect.poll(() => failedUrls).toEqual([[], [youtubeUrl], [youtubeUrl, rutubeUrl]])
})

test('keeps epoch findings, runs music on demand and restores its verified results on reselection', async ({ page }) => {
  let releaseMusic!: () => void
  const pauseMusic = new Promise<void>(resolve => { releaseMusic = resolve })
  const runs = await fixtures(page, { pauseMusic })
  await page.goto('/')
  await startResearch(page).click()
  await expect(page.getByText('Исследование завершено', { exact: true })).toBeVisible()
  const history = await openReport(page, 'История')
  const music = await openReport(page, 'Музыка')
  await expect(music.getByRole('heading', { name: 'История создания' })).toBeVisible()
  await expect(music.getByText(firstMusic, { exact: true })).toBeVisible()
  await expect(music.getByText('Описание звучания первой композиции.', { exact: true })).toBeVisible()
  await expect(history.getByRole('heading', { name: 'История создания' })).toHaveCount(0)
  await expect(page.getByText(firstMusic, { exact: true })).toHaveCount(1)
  expect(runs).toEqual([{ country_key: 'RU', year: 1988, recording_id: kino.recording_id }])
  await expect(page.getByText('1 из 2', { exact: true })).toBeVisible()

  await page.getByRole('button', { name: 'AI Lab', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Context Inspector' })).toBeVisible()
  const checker = page.locator('details.inspect-card').filter({ has: page.locator('summary strong').getByText('Фактчекер', { exact: true }) })
  await checker.locator('summary').first().click()
  await checker.getByText('Проверка: Историк', { exact: true }).click()
  await checker.getByText('User Prompt', { exact: true }).click()
  await expect(checker.getByText(/Контекст исследования:/)).toContainText('"country_key":"RU"')
  await expect(checker.getByText(/Контекст исследования:/)).not.toContainText('Группа крови')
  const reviewedSection = checker.getByText('Рассказ после проверки', { exact: true })
  await reviewedSection.click()
  await expect(reviewedSection.locator('..').getByText(epochText, { exact: true })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: 'Вызов инструмента' })).toHaveCount(0)

  await page.getByRole('button', { name: 'Карта', exact: true }).click()
  try {
    await selectRecording(page, second)
    await expect(page.getByText('2 из 2', { exact: true })).toBeVisible()
    await expect.poll(() => runs).toEqual([
      { country_key: 'RU', year: 1988, recording_id: kino.recording_id },
      { country_key: 'RU', year: 1988, recording_id: second.recording_id, part: 'music' },
    ])
    await openReport(page, 'История')
    await expect(history.getByText(epochText, { exact: true })).toBeVisible()
    await expect(music.getByText(firstMusic, { exact: true })).toHaveCount(0)
    await expect(music.getByText(secondMusic, { exact: true })).toHaveCount(0)
  } finally {
    releaseMusic()
  }
  await expect(page.getByText('Исследование завершено', { exact: true })).toBeVisible()
  await openReport(page, 'Музыка')
  await expect(music.getByText(secondMusic, { exact: true })).toBeVisible()
  await expect(music.getByText(firstMusic, { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'AI Lab', exact: true }).click()
  await expect(page.getByRole('row').filter({ hasText: 'Cache hit' })).toContainText('Попадание')
  const agentStarts = page.getByRole('row').filter({ hasText: 'Запуск агента' })
  await expect(agentStarts).toHaveCount(1)
  await expect(agentStarts).toContainText('Музыковед')
  await page.getByRole('button', { name: 'Карта', exact: true }).click()
  await selectRecording(page, kino)
  await openReport(page, 'Музыка')
  await expect(music.getByText(firstMusic, { exact: true })).toBeVisible()
  await expect(music.getByText(secondMusic, { exact: true })).toHaveCount(0)
  await expect(startResearch(page)).toBeVisible()
  expect(runs).toHaveLength(2)
})

test('keeps the selected recording when all sources are exhausted and allows manual selection', async ({ page }) => {
  const runs = await fixtures(page, { playbackUnavailable: true })
  await page.goto('/')
  const picker = recordingPicker(page)
  await expect(picker).toHaveText('Кино — Группа крови')
  await expect(page.getByText('Доступные источники исчерпаны')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Повторить поиск' })).toBeVisible()
  await selectRecording(page, second)
  await expect(page.getByText('2 из 2', { exact: true })).toBeVisible()
  await expect(page.locator('iframe')).toHaveAttribute('src', /zvuk/)
  expect(runs).toHaveLength(0)
  await expect(startResearch(page)).toHaveCount(1)
  await startResearch(page).click()
  await expect.poll(() => runs).toEqual([{ country_key: 'RU', year: 1988, recording_id: second.recording_id }])
})

test('commits the keyboard and pointer selections, opens a non-empty random era and keeps classics separate', async ({ page }) => {
  const runs = await fixtures(page)
  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Исследовать эпоху', exact: true })).toBeVisible()
  const slider = page.getByRole('slider', { name: 'Год эпохи' })
  await slider.focus()
  await page.keyboard.down('ArrowRight')
  await page.keyboard.down('ArrowRight')
  await page.keyboard.down('ArrowRight')
  await expect(page.getByRole('heading', { name: 'СССР → Россия • 1991' })).toBeVisible()
  expect(runs).toHaveLength(0)
  await page.keyboard.up('ArrowRight')
  await expect(page.getByText('В каталоге нет композиций этой эпохи')).toBeVisible()
  expect(runs).toHaveLength(0)
  const bounds = (await slider.boundingBox())!
  await page.mouse.move(bounds.x + bounds.width * .65, bounds.y + bounds.height / 2)
  await page.mouse.down()
  await page.mouse.move(bounds.x + bounds.width * .8, bounds.y + bounds.height / 2, { steps: 6 })
  await expect.poll(async () => Number(await slider.inputValue())).toBeGreaterThan(2000)
  expect(await page.evaluate(() => JSON.parse(localStorage.getItem('melodia.selected-era.v1')!).year)).toBe(1991)
  const pointerYear = Number(await slider.inputValue())
  expect(runs).toHaveLength(0)
  await page.mouse.up()
  await expect.poll(() => page.evaluate(() => JSON.parse(localStorage.getItem('melodia.selected-era.v1')!).year))
    .toBe(pointerYear)
  expect(runs).toHaveLength(0)
  await page.getByRole('button', { name: 'Случайная эпоха' }).click()
  expect(runs).toHaveLength(0)
  await expect(page.getByRole('heading', { name: /• (1980|1988)$/ })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Медиаплеер' })).toBeVisible()
  await page.getByRole('button', { name: 'Великобритания', exact: true }).click()
  await expect(page.getByRole('button', { name: 'Исследовать эпоху', exact: true })).toBeVisible()
  expect(runs).toHaveLength(0)
  await page.getByRole('button', { name: 'Вечная классика' }).click()
  await expect(page.getByRole('heading', { name: 'Вечная классика' })).toBeVisible()
  await page.getByRole('button', { name: /1812 год/ }).click()
  await expect(page.getByText(/Российская империя · 1880/)).toBeVisible()
  await expect(slider).toHaveCount(0)
  expect(runs).toHaveLength(0)
})

test('cancelling a running research aborts its stream and records the cancellation', async ({ page }) => {
  await fixtures(page)
  await page.addInitScript(() => {
    const fetchResource = window.fetch
    window.fetch = (input, init) => {
      if (input !== '/api/research/stream') return fetchResource(input, init)
      const target = { run_id: 'cancel-fixture', ...JSON.parse(String(init?.body)) }
      return Promise.resolve(new Response(new ReadableStream({
        start(controller) {
          controller.enqueue(new TextEncoder().encode('event: research_started\ndata: ' + JSON.stringify(target) + '\n\n'))
          init?.signal?.addEventListener('abort', () => {
            sessionStorage.setItem('test-cancelled', 'true')
            controller.error(init.signal?.reason)
          }, { once: true })
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  })
  await page.goto('/')
  await startResearch(page).click()
  await expect(page.getByRole('status').filter({ hasText: 'В процессе исследования' })).toBeVisible()
  await page.getByRole('button', { name: 'Отменить исследование' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Исследование отменено' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('test-cancelled'))).toBe('true')
  await page.getByRole('button', { name: 'AI Lab', exact: true }).click()
  await expect(page.getByText('Отменено в этой вкладке', { exact: true }).locator('..')).toHaveText('Отменено в этой вкладке1')
})

test('streams a verified card before completion and rejects duplicate starts', async ({ page }) => {
  await fixtures(page)
  await page.addInitScript(() => {
    const fetchResource = window.fetch
    window.fetch = (input, init) => {
      if (input !== '/api/research/stream') return fetchResource(input, init)
      const count = Number(sessionStorage.getItem('manual-starts')) + 1
      sessionStorage.setItem('manual-starts', String(count))
      const target = { run_id: 'staged', ...JSON.parse(String(init?.body)) }
      return Promise.resolve(new Response(new ReadableStream({
        start(controller) {
          const send = (name: string, value: object) => controller.enqueue(new TextEncoder().encode(
            'event: ' + name + '\ndata: ' + JSON.stringify(value) + '\n\n',
          ))
          const trace = { ...target, status: 'running', elapsed_ms: 10, run_elapsed_ms: 10, call_count: 1 }
          send('research_started', target)
          send('agent_started', { ...trace, role: 'musicologist', event: 'agent_started' })
          init?.signal?.addEventListener('abort', () => {
            sessionStorage.setItem('manual-aborted', 'true')
            controller.error(init.signal?.reason)
          }, { once: true })
          window.addEventListener('publish-fixture', () => {
            send('agent_finished', { ...trace, role: 'musicologist', status: 'ok', event: 'agent_finished' })
            send('agent_started', { ...trace, role: 'historian', event: 'agent_started' })
            send('category_processed', { ...trace, role: 'musicologist', status: 'ok', event: 'category_processed',
              run_elapsed_ms: 120, narrative: { role: 'musicologist', recording_id: target.recording_id,
                text: 'Проверенная ранняя публикация.', review_status: 'model_reviewed', sources: [], origin: 'fresh' } })
          }, { once: true })
        },
      }), { headers: { 'Content-Type': 'text/event-stream' } }))
    }
  })
  await page.goto('/')
  const start = startResearch(page)
  await expect(start).toBeVisible()
  expect(await page.evaluate(() => sessionStorage.getItem('manual-starts'))).toBeNull()
  await expect(start).toBeEnabled()
  await start.evaluate(button => { (button as HTMLButtonElement).click(); (button as HTMLButtonElement).click() })
  await expect(page.getByText(/Пошёл искать нужную пластинку/)).toBeVisible()
  await page.evaluate(() => window.dispatchEvent(new Event('publish-fixture')))
  await expect(page.getByText('Проверенная ранняя публикация.')).toBeVisible()
  await expect(page.getByText(/Историк · Сдувает пыль/)).toBeVisible()
  await expect(page.getByText('1 из 5', { exact: true })).toBeVisible()
  await expect(page.getByRole('progressbar')).toHaveAttribute('value', '1')
  await expect(page.getByRole('status').filter({ hasText: 'В процессе исследования' })).toBeVisible()
  await expect(page.getByText('Параллельно идёт проверка')).toHaveCount(0)
  expect(await page.evaluate(() => sessionStorage.getItem('manual-starts'))).toBe('1')
  await page.getByRole('button', { name: 'Великобритания', exact: true }).click()
  await expect(start).toBeVisible()
  await expect(page.getByText('Проверенная ранняя публикация.')).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('manual-aborted'))).toBe('true')
  expect(await page.evaluate(() => sessionStorage.getItem('manual-starts'))).toBe('1')
})

test('classical work selection uses its own stream, results and playable parts', async ({ page }) => {
  const runs = await fixtures(page)
  const classicalRuns: string[] = []
  page.on('request', request => {
    if (request.url().endsWith('/api/research/classical/stream')) classicalRuns.push(request.postDataJSON().work_id)
  })
  await page.goto('/')
  await startResearch(page).click()
  await expect(page.getByText('Исследование завершено', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Вечная классика' }).click()
  expect(classicalRuns).toHaveLength(0)
  await startResearch(page).click()
  await expect(page.getByText('Исследование завершено', { exact: true })).toBeVisible()
  const music = await openReport(page, 'Музыка')
  await expect(music.getByText('Справка moonlight', { exact: true })).toBeVisible()
  await expect(music.getByRole('heading', { name: 'История создания' })).toBeVisible()
  await expect(music.getByText('Создание moonlight', { exact: true })).toBeVisible()
  await expect(music.getByText('Премьера moonlight', { exact: true })).toBeVisible()
  await expect(page.getByText('Премьера moonlight', { exact: true })).toHaveCount(1)
  await page.getByRole('combobox', { name: 'Часть произведения' }).selectOption('2')
  await expect(page.locator('audio')).toHaveAttribute('src', /Moonlight_Sonata_Presto/)
  await page.getByRole('button', { name: /Симфония № 3/ }).click()
  expect(classicalRuns).toHaveLength(1)
  await startResearch(page).click()
  await expect(page.getByText('Исследование завершено', { exact: true })).toBeVisible()
  await openReport(page, 'Музыка')
  await expect(page.getByText('Справка moonlight', { exact: true })).toHaveCount(0)
  await expect(music.getByText('Справка eroica', { exact: true })).toBeVisible()
  await expect(music.getByText('Создание eroica', { exact: true })).toBeVisible()
  await expect(music.getByText('Премьера eroica', { exact: true })).toBeVisible()
  await expect(music.locator('.report').locator('h4, p')).toHaveText([
    'Композиция', 'Справка eroica', 'Премьера eroica', 'История создания', 'Создание eroica',
  ])
  expect(classicalRuns).toEqual(['moonlight', 'eroica'])
  expect(runs).toHaveLength(1)
})

test('BUG-003: restores research after reload without another model stream', async ({ page }) => {
  const runs = await fixtures(page)
  const streams: string[] = []

  page.on('request', request => {
    if (new URL(request.url()).pathname === '/api/research/stream') {
      streams.push(request.url())
    }
  })

  await page.goto('/')

  await startResearch(page).click()

  await expect(
    page.getByText(
      '\u0418\u0441\u0441\u043b\u0435\u0434\u043e\u0432\u0430\u043d\u0438\u0435 \u0437\u0430\u0432\u0435\u0440\u0448\u0435\u043d\u043e',
      { exact: true },
    ),
  ).toBeVisible()

  await openReport(page, '\u0418\u0441\u0442\u043e\u0440\u0438\u044f')

  await expect(
    page.getByText(epochText, { exact: true }),
  ).toBeVisible()

  expect(runs).toHaveLength(1)
  expect(streams).toHaveLength(1)

  const restored = page.waitForResponse(
    response =>
      new URL(response.url()).pathname === '/api/research/context'
      && response.request().method() === 'POST'
      && response.ok()
      && response.request().postDataJSON().recording_id === kino.recording_id,
  )

  await page.reload()
  await restored

  await expect(
    page.getByText(
      '\u0421\u043e\u0445\u0440\u0430\u043d\u0451\u043d\u043d\u044b\u0435 \u0440\u0435\u0437\u0443\u043b\u044c\u0442\u0430\u0442\u044b',
      { exact: true },
    ),
  ).toBeVisible()

  await openReport(page, '\u0418\u0441\u0442\u043e\u0440\u0438\u044f')

  await expect(
    page.getByText(epochText, { exact: true }),
  ).toBeVisible()

  expect(runs).toHaveLength(1)
  expect(streams).toHaveLength(1)
})
