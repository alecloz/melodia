import { spawn } from 'node:child_process'
import { readFile } from 'node:fs/promises'
import { chromium } from '@playwright/test'

const [matrix, ...ids] = process.argv.slice(2)
const { positions } = JSON.parse((await readFile(matrix, 'utf8')).replace(/^\uFEFF/, ''))
const jobs = ids.map(id => {
  const row = positions.find(row => row.sources.some(source => new URL(source.embed_url).pathname === '/embed/' + id))
  if (!row) throw new Error('Unknown video ID: ' + id)
  return { row, id, source: row.sources.find(source => new URL(source.embed_url).pathname === '/embed/' + id) }
})
const origin = 'http://127.0.0.1:5182'
const server = spawn(process.execPath, ['frontend/node_modules/vite/bin/vite.js', 'frontend', '--host', '127.0.0.1', '--port', '5182', '--strictPort'], { stdio: 'ignore' })
const results = []
try {
  for (let attempt = 0; attempt < 30; attempt++) {
    if (await fetch(origin).then(response => response.ok).catch(() => false)) break
    await new Promise(resolve => setTimeout(resolve, 200))
  }
  for (const headless of [true, false]) {
    const browser = await chromium.launch({ channel: 'chrome', headless })
    try {
      for (const { row, source, id } of jobs) {
        const page = await browser.newPage()
        try {
          // Pin the catalog response to the same candidate in all modes.
          await page.route(origin + '/api/**', route => {
            const path = new URL(route.request().url()).pathname
            const recording = { ...row, country_key: 'RU', release_year: 1988, evidence_ids: [] }
            const payload = path === '/api/catalog' ? { recordings: [recording] }
              : path === '/api/playback' ? { sources: [{ ...source, media_type: 'video', verification: 'source_found' }], search_available: false }
                : path === '/api/catalog/eras' ? [] : { user: null }
            return route.fulfill({ json: payload })
          })
          let referer = null
          page.on('request', async request => {
            if (request.url().startsWith(source.embed_url)) referer = await request.headerValue('referer')
          })
          await page.goto(origin, { waitUntil: 'domcontentloaded', timeout: 15000 })
          const player = page.frameLocator('iframe')
          await player.locator('button.ytp-large-play-button').click({ timeout: 4500 }).catch(async () => {
            if (await player.locator('video').evaluate(video => video.paused, undefined, { timeout: 700 }).catch(() => false)) {
              await player.locator('button.ytp-play-button').click({ timeout: 1200 }).catch(() => {})
            }
          })
          await page.waitForFunction(() => /подтверждён\.|\((150|101|153|100|5|2)\)/.test(document.querySelector('.network-note')?.textContent ?? '') &&
            !document.querySelector('.network-note').textContent.includes('ещё не подтверждён'), { }, { timeout: 8500 }).catch(() => {})
          const note = await page.locator('.network-note').textContent({ timeout: 3000 }).catch(() => '')
          results.push({ id, headless, route: 'melodia', referer, state: note })
          await page.goto(source.source_url, { waitUntil: 'domcontentloaded', timeout: 15000 })
          await page.locator('button.ytp-large-play-button').click({ timeout: 3500 }).catch(() => {})
          const watch = await page.waitForFunction(() => {
            const player = document.querySelector('#movie_player')
            const video = player?.querySelector('video')
            const error = document.querySelector('.ytp-error-content-wrap')?.innerText
            const market = window.ytcfg?.get?.('GL')
            if (error) return { playback: 'unverified', reason: error, market }
            if (!video || video.paused || player.classList.contains('ad-showing')) {
              window.playbackAuditTime = undefined
              return false
            }
            window.playbackAuditTime ??= video.currentTime
            return video.currentTime - window.playbackAuditTime > 0.75 && { playback: 'verified', market }
          }, undefined, { timeout: 9500, polling: 200 }).then(handle => handle.jsonValue())
            .catch(() => ({ playback: 'unverified', reason: 'no_content_progress' }))
          results.push({ id, headless, route: 'watch', ...watch })
        } catch (error) {
          results.push({ id, headless, reason: error.name, detail: error.message.split('\n')[0] })
        } finally {
          await page.close()
        }
      }
    } finally {
      await browser.close()
    }
  }
} finally {
  server.kill()
  console.log(JSON.stringify(results, null, 2))
}
