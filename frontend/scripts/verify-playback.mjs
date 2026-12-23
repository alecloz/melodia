import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

const [matrix, limitArg, environment] = process.argv.slice(2)
const limit = Number(limitArg)
if (!matrix || !Number.isInteger(limit) || limit < 1 || limit > 369 || !environment) {
  throw new Error('Provide a matrix, an attempt budget from 1 to 369 and an environment description.')
}
const { positions } = JSON.parse((await readFile(matrix, 'utf8')).replace(/^\uFEFF/, ''))
const ordered = positions.filter(row => row.playback !== 'verified').sort((a, b) =>
  a.era_verified - b.era_verified || a.position - b.position ||
  a.year % 10 - b.year % 10 || a.year - b.year || a.country.localeCompare(b.country))
const queues = ordered.map(row => ({ row, sources: row.sources.filter(source =>
  !(row.browser ?? []).some(check => check.embed_url === source.embed_url &&
    (check.status !== 'unverified' || check.environment === environment))) })).filter(job => job.sources.length)
if (!queues.length) process.exit(0)

const port = '5183'
const origin = 'http://127.0.0.1:' + port
const server = spawn(process.execPath, ['frontend/node_modules/vite/bin/vite.js', 'frontend', '--host', '127.0.0.1', '--port', port, '--strictPort'], { stdio: 'ignore' })
let browser

async function checkYouTube(page, source) {
  const url = new URL(source.embed_url)
  if (url.origin !== 'https://www.youtube.com' || !/^\/embed\/[A-Za-z0-9_-]{11}$/.test(url.pathname)) {
    return { status: 'unverified', error: 'invalid_embed_url' }
  }
  await page.goto(origin + '/player-check', { waitUntil: 'domcontentloaded', timeout: 10000 })
  return page.evaluate(address => new Promise(resolve => {
    let interval
    let ready = false
    let settled = false
    const finish = (status, error) => {
      if (settled) return
      settled = true
      clearInterval(interval)
      clearTimeout(timeout)
      resolve({ status, error, ready })
    }
    const timeout = setTimeout(() => finish('unverified', ready ? 'no_content_progress' : 'player_not_ready'), 12000)
    const embed = new URL(address)
    embed.searchParams.set('enablejsapi', '1')
    embed.searchParams.set('origin', location.origin)
    embed.searchParams.set('playsinline', '1')
    const frame = document.createElement('iframe')
    frame.width = '640'
    frame.height = '360'
    frame.referrerPolicy = 'strict-origin-when-cross-origin'
    frame.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture'
    frame.src = embed.href
    document.body.append(frame)
    const api = document.createElement('script')
    window.onYouTubeIframeAPIReady = () => {
      if (settled) return
      new window.YT.Player(frame, {
        events: {
          onReady: ({ target }) => {
            ready = true
            target.mute()
            target.playVideo()
          },
          onError: ({ data }) => finish('failed', data),
          onAutoplayBlocked: () => finish('unverified', 'autoplay_blocked'),
          onStateChange: ({ target, data }) => {
            clearInterval(interval)
            if (data !== 1 || settled) return
            const start = target.getCurrentTime()
            interval = setInterval(() => {
              if (target.getCurrentTime() - start > 0.75) finish('verified')
            }, 200)
          },
        },
      })
    }
    api.src = 'https://www.youtube.com/iframe_api'
    api.onerror = () => finish('unverified', 'iframe_api_load_failed')
    document.head.append(api)
  }), url.href)
}

async function checkAppEmbed(page, source) {
  await page.goto(origin, { waitUntil: 'domcontentloaded', timeout: 10000 })
  const inner = page.frameLocator('iframe')
  const play = 'button[class*="play"], [role=button][aria-label*="Play"], button[aria-label*="Воспроизвести"], .playbutton'
  await inner.locator(play).first().click({ timeout: 3500 }).catch(() => {})
  if (source.provider === 'bandcamp') {
    const audio = inner.locator('audio').first()
    const progress = await audio.evaluate(media => new Promise(resolve => {
      const start = media.currentTime
      const timer = setInterval(() => {
        if (!media.paused && media.currentTime > start + 0.75) {
          clearInterval(timer)
          clearTimeout(timeout)
          resolve(true)
        }
      }, 200)
      const timeout = setTimeout(() => { clearInterval(timer); resolve(false) }, 8000)
    }), undefined, { timeout: 3000 }).catch(() => false)
    return progress ? { status: 'verified' } : { status: 'unverified', error: 'no_audio_progress' }
  }
  const confirmed = await page.waitForFunction(() =>
    (document.querySelector('.network-note')?.textContent ?? '').includes('Запуск в этом плеере подтверждён.'),
  undefined, { timeout: 8500 }).then(() => true).catch(() => false)
  return confirmed ? { status: 'verified' } : { status: 'unverified', error: 'no_content_progress' }
}

try {
  for (let attempt = 0; attempt < 30; attempt++) {
    if (await fetch(origin).then(response => response.ok).catch(() => false)) break
    await new Promise(resolve => setTimeout(resolve, 200))
  }
  browser = await chromium.launch({ channel: 'chrome' })
  let attempts = 0
  await Promise.all(Array.from({ length: 3 }, async () => {
    const page = await browser.newPage()
    let active
    await page.route(origin + '/player-check', route => route.fulfill({
      contentType: 'text/html', body: '<!doctype html><meta charset="utf-8"><title>Playback check</title>',
    }))
    await page.route(origin + '/api/**', route => {
      const { row, source } = active
      const path = new URL(route.request().url()).pathname
      const payload = path === '/api/catalog' ? { recordings: [{ ...row, country_key: 'RU', release_year: 1988, evidence_ids: [] }] }
        : path === '/api/playback' ? { sources: [{ ...source, media_type: source.provider === 'bandcamp' ? 'audio' : 'video',
          verification: 'source_found' }], search_available: false }
          : path === '/api/catalog/eras' ? [] : { user: null }
      return route.fulfill({ json: payload })
    })
    try {
      while (queues.length && attempts < limit) {
        attempts++
        const job = queues.shift()
        const source = job.sources.shift()
        active = { row: job.row, source }
        let result
        try {
          result = await (source.provider === 'youtube' ? checkYouTube(page, source) : checkAppEmbed(page, source))
        } catch (error) {
          result = { status: 'unverified', error: error.name }
        }
        console.log(JSON.stringify({ recording_id: job.row.recording_id, embed_url: source.embed_url, ...result }))
        if (result.status !== 'verified' && job.sources.length) queues.push(job)
      }
    } finally {
      await page.close()
    }
  }))
} finally {
  await browser?.close()
  server.kill()
}
