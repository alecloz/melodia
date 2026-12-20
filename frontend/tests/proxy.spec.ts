import { createServer } from 'node:http'
import type { AddressInfo } from 'node:net'
import { expect, test } from '@playwright/test'
import { createServer as createViteServer } from 'vite'

test('Vite closes the upstream research request when browser leaves before SSE headers', async () => {
  let arrived = false
  let closed = false
  const upstream = createServer((request, response) => {
    request.resume()
    request.on('end', () => { arrived = true })
    response.on('close', () => { closed = true })
    // Keep headers pending until the client disconnects.
  })
  await new Promise<void>(resolve => upstream.listen(0, '127.0.0.1', resolve))
  const upstreamPort = (upstream.address() as AddressInfo).port
  const vite = await createViteServer({
    optimizeDeps: { noDiscovery: true },
    server: { host: '127.0.0.1', port: 0, proxy: { '/api': { target: `http://127.0.0.1:${upstreamPort}` } } },
  })
  const controller = new AbortController()
  try {
    await vite.listen()
    const port = (vite.httpServer!.address() as AddressInfo).port
    const pending = fetch(`http://127.0.0.1:${port}/api/research/stream`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ country_key: 'RU', year: 1988 }),
      signal: controller.signal,
    }).catch(error => error)
    await expect.poll(() => arrived).toBe(true)
    controller.abort()
    expect(await pending).toHaveProperty('name', 'AbortError')
    await expect.poll(() => closed).toBe(true)
  } finally {
    controller.abort()
    upstream.closeAllConnections()
    await Promise.all([vite.close(), new Promise<void>(resolve => upstream.close(() => resolve()))])
  }
})
