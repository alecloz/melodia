import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

const [matrixPath, limitArg = '3'] = process.argv.slice(2)
const limit = Number(limitArg)
if (!matrixPath || !Number.isInteger(limit) || limit < 1 || limit > 12) {
  throw new Error('Usage: node scripts/audit-youtube.mjs <coverage.json> [1..12]')
}

const { positions } = JSON.parse((await readFile(matrixPath, 'utf8')).replace(/^\uFEFF/, ''))
const marketOrder = ['ENGLAND', 'RU', 'US']
const candidates = row => row.sources.filter(source => source.provider === 'youtube' &&
  !(row.browser ?? []).some(check => check.embed_url === source.embed_url && check.status !== 'unverified'))
const queues = marketOrder.map(market => positions.filter(row =>
  row.country === market && row.playback !== 'verified' && candidates(row).length))
const jobs = []
while (jobs.length < limit && queues.some(queue => queue.length)) {
  for (const queue of queues) {
    if (queue.length && jobs.length < limit) jobs.push(queue.shift())
  }
}

const origin = 'http://127.0.0.1:5173'
const browser = await chromium.launch({ channel: process.env.MELODIA_CHROME_CHANNEL || 'chrome' })
try {
  const page = await browser.newPage()
  await page.route(`${origin}/playback-audit`, route => route.fulfill({
    contentType: 'text/html',
    body: '<!doctype html><meta charset="utf-8"><title>Melodia playback audit</title>',
  }))
  const results = []
  for (const row of jobs) {
    for (const source of candidates(row).slice(0, 2)) {
      await page.goto(`${origin}/playback-audit`)
      const videoId = new URL(source.embed_url).pathname.match(/^\/embed\/([A-Za-z0-9_-]{11})$/)?.[1]
      if (!videoId) continue
      const result = await page.evaluate(id => new Promise(resolve => {
        let player
        let interval
        let ready = false
        let settled = false
        const finish = (status, error) => {
          if (settled) return
          settled = true
          clearInterval(interval)
          clearTimeout(timeout)
          resolve({ status, ready, error })
        }
        const timeout = setTimeout(() => finish('unverified', ready ? 'no_progress' : 'player_not_ready'), 13000)
        const frame = document.createElement('iframe')
        frame.width = '640'
        frame.height = '360'
        frame.referrerPolicy = 'strict-origin-when-cross-origin'
        frame.allow = 'autoplay; encrypted-media; fullscreen; picture-in-picture'
        frame.src = `https://www.youtube.com/embed/${id}?enablejsapi=1&playsinline=1&origin=${encodeURIComponent(location.origin)}`
        document.body.append(frame)
        const api = document.createElement('script')
        window.onYouTubeIframeAPIReady = () => {
          if (settled) return
          player = new window.YT.Player(frame, {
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
                }, 250)
              },
            },
          })
        }
        api.src = 'https://www.youtube.com/iframe_api'
        api.onerror = () => finish('unverified', 'iframe_api_load_failed')
        document.head.append(api)
      }), videoId)
      results.push({ recording_id: row.recording_id, embed_url: source.embed_url, ...result })
      if (result.status === 'verified') break
    }
  }
  console.log(JSON.stringify(results, null, 2))
} finally {
  await browser.close()
}
