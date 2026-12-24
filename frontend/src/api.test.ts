import { afterEach, describe, expect, it, vi } from 'vitest'
import { beginGoogleLogin, parseFrame, researchStream } from './api'
import type { Era } from './api'

const era: Era = { country_key: 'RU', year: 1988 }
const frame = (name: string, value: object) => `event: ${name}\r\ndata: ${JSON.stringify(value)}\r\n\r\n`

afterEach(() => vi.unstubAllGlobals())

it('rejects authorization URLs outside the configured Google endpoint', async () => {
  const fetch = vi.fn().mockResolvedValue(new Response(
    JSON.stringify({ authorization_url: 'https://other.example.test/o/oauth2/v2/auth' }),
  ))
  vi.stubGlobal('fetch', fetch)
  await expect(beginGoogleLogin(new AbortController().signal)).rejects.toThrow('Invalid Google authorization endpoint')
  expect(fetch).toHaveBeenCalledWith('/api/auth/google/login', expect.objectContaining({
    method: 'POST', redirect: 'error', headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
  }))
})

describe('SSE', () => {
  it('joins data lines and ignores keep-alive comments', () => {
    expect(parseFrame(': heartbeat')).toBeNull()
    expect(parseFrame('event: progress\r\ndata: {"value":\r\ndata: 3}'))
      .toEqual({ name: 'progress', data: { value: 3 } })
  })

  it('handles split UTF-8 frames, foreign run IDs and a terminal result', async () => {
    const result = { ...era, run_id: 'our-id', status: 'ok', published_claims: [{ text: 'Музыка' }] }
    const trace = { run_id: 'our-id', role: 'musicologist', event: 'agent_started' }
    const payload = new TextEncoder().encode(
      frame('research_started', { ...era, run_id: 'our-id' }) +
      frame('agent_started', { ...trace, run_id: 'old-id' }) +
      frame('agent_started', trace) +
      frame('research_finished', { ...result, run_id: 'old-id' }) +
      frame('research_finished', result),
    )
    const stream = new ReadableStream({
      start(controller) {
        for (const byte of payload) controller.enqueue(new Uint8Array([byte]))
        controller.close()
      },
    })
    const fetch = vi.fn().mockResolvedValue(new Response(stream, { headers: { 'Content-Type': 'text/event-stream' } }))
    vi.stubGlobal('fetch', fetch)
    const start = vi.fn()
    const receive = vi.fn()
    await expect(researchStream(era, new AbortController().signal, start, receive)).resolves.toEqual(result)
    expect(start).toHaveBeenCalledExactlyOnceWith('our-id')
    expect(receive).toHaveBeenCalledExactlyOnceWith(trace)
    expect(fetch.mock.calls[0][1].body).toBe(JSON.stringify(era))
  })

  it('reports a structured terminal error', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      frame('research_started', { ...era, run_id: 'our-id' }) +
      frame('error', { error: { status: 503, code: 'MODEL_UNAVAILABLE', run_id: 'our-id' } }),
      { headers: { 'Content-Type': 'text/event-stream' } },
    )))
    await expect(researchStream(era, new AbortController().signal, vi.fn(), vi.fn()))
      .rejects.toMatchObject({ details: { status: 503, code: 'MODEL_UNAVAILABLE' } })
  })

  it('distinguishes an HTTP admission error with Retry-After from an agent event', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ error: { status: 429, code: 'RESEARCH_IN_PROGRESS' } }),
      { status: 429, headers: { 'Retry-After': '2' } },
    )))
    const onStart = vi.fn()
    await expect(researchStream(era, new AbortController().signal, onStart, vi.fn())).rejects.toMatchObject({
      details: { status: 429, code: 'RESEARCH_IN_PROGRESS' }, retryAfterMs: 2000,
    })
    expect(onStart).not.toHaveBeenCalled()
  })
})

describe('SSE recording identity', () => {
  it('accepts an automatically selected recording', async () => {
    const target = { ...era, recording_id: 'track-a', run_id: 'our-id' }
    const result = { ...target, status: 'ok' }

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      frame('research_started', target) +
      frame('research_finished', result),
      { headers: { 'Content-Type': 'text/event-stream' } },
    )))

    const onStart = vi.fn()
    await expect(researchStream(
      era, new AbortController().signal, onStart, vi.fn(),
    )).resolves.toEqual(result)
    expect(onStart).toHaveBeenCalledExactlyOnceWith('our-id')
  })

  it('rejects a recording changed during research', async () => {
    const target = { ...era, recording_id: 'track-a', run_id: 'our-id' }

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      frame('research_started', target) +
      frame('research_finished', { ...target, recording_id: 'track-b' }),
      { headers: { 'Content-Type': 'text/event-stream' } },
    )))

    const onStart = vi.fn()
    await expect(researchStream(
      era, new AbortController().signal, onStart, vi.fn(),
    )).rejects.toThrow('Research stream ended before the terminal event')
    expect(onStart).toHaveBeenCalledExactlyOnceWith('our-id')
  })

  it('rejects substitution of an explicitly requested recording', async () => {
    const query = { ...era, recording_id: 'track-a' }
    const target = { ...era, recording_id: 'track-b', run_id: 'our-id' }

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(
      frame('research_started', target) +
      frame('research_finished', target),
      { headers: { 'Content-Type': 'text/event-stream' } },
    )))

    const onStart = vi.fn()
    await expect(researchStream(
      query, new AbortController().signal, onStart, vi.fn(),
    )).rejects.toThrow('Research stream ended before the terminal event')
    expect(onStart).not.toHaveBeenCalled()
  })
})
