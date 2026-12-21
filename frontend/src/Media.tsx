import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRightLeft, ExternalLink, Headphones, LoaderCircle, Music2 } from 'lucide-react'
import type { Candidate, Era, Provider, Recording } from './api'
import { errorText, getPlayback } from './api'

const providerName = { bandcamp: 'Bandcamp', rutube: 'RUTUBE', youtube: 'YouTube' }
const playbackOrder: Provider[] = ['bandcamp', 'rutube', 'youtube']
const playbackProgressSeconds = 0.75
type PlaybackFailure = 'embed_blocked' | 'player_error' | 'not_ready'
type YouTubePlayer = { destroy: () => void; getCurrentTime: () => number }
type YouTubeApi = {
  Player: new (frame: HTMLIFrameElement, config: {
    events: {
      onReady: () => void
      onError: (event: { data: number }) => void
      onStateChange: (event: { data: number; target: YouTubePlayer }) => void
    }
  }) => YouTubePlayer
}
type YouTubeWindow = Window & { YT?: YouTubeApi; onYouTubeIframeAPIReady?: () => void }
let youtubeApi: Promise<YouTubeApi> | undefined

function loadYouTubeApi() {
  const browser = window as YouTubeWindow
  if (browser.YT?.Player) return Promise.resolve(browser.YT)
  youtubeApi ??= new Promise<YouTubeApi>((resolve, reject) => {
    const script = document.createElement('script')
    const previous = browser.onYouTubeIframeAPIReady
    const finish = (error?: Error) => {
      clearTimeout(timeout)
      browser.onYouTubeIframeAPIReady = previous
      if (error || !browser.YT?.Player) {
        script.remove()
        reject(error ?? new Error('YouTube player API unavailable'))
      } else {
        resolve(browser.YT)
      }
    }
    const timeout = window.setTimeout(() => finish(new Error('YouTube player API timed out')), 12000)
    browser.onYouTubeIframeAPIReady = () => {
      finish()
      previous?.()
    }
    script.src = 'https://www.youtube.com/iframe_api'
    script.async = true
    script.onerror = () => finish(new Error('YouTube player API failed to load'))
    document.head.appendChild(script)
  }).catch((error: unknown) => {
    youtubeApi = undefined
    throw error
  })
  return youtubeApi
}

function embedAddress(candidate: Candidate): string | undefined {
  try {
    const url = new URL(candidate.embed_url)
    const expected = {
      bandcamp: ['bandcamp.com', '/EmbeddedPlayer/'],
      rutube: ['rutube.ru', '/play/embed/'],
      youtube: ['www.youtube.com', '/embed/'],
    }
    const [host, path] = expected[candidate.provider]
    if (url.protocol !== 'https:' || url.host !== host || url.username || url.password || !url.pathname.startsWith(path)) return
    if (candidate.provider === 'youtube') {
      url.searchParams.set('enablejsapi', '1')
      url.searchParams.set('origin', window.location.origin)
    }
    return url.href
  } catch {
    return undefined
  }
}

export function ProviderFrame({ candidate, title, onFailure, onPlayback }: {
  candidate: Candidate; title: string; onFailure: (reason?: PlaybackFailure) => void; onPlayback?: () => void
}) {
  const iframe = useRef<HTMLIFrameElement>(null)
  const address = embedAddress(candidate)
  useEffect(() => {
    const frame = iframe.current
    if (!address || !frame) {
      onFailure()
      return
    }
    let active = true
    let player: YouTubePlayer | undefined
    let playbackCheck: number | undefined
    let rutubeTime: number | undefined
    let rutubeAd = false
    let rutubePlaying = false
    let confirmed = false
    const ready = () => clearTimeout(timeout)
    const timeout = window.setTimeout(() => onFailure('not_ready'), 20000)
    const origin = new URL(address).origin

    function confirmPlayback() {
      if (!active || confirmed) return
      confirmed = true
      window.clearInterval(playbackCheck)
      onPlayback?.()
    }

    function onMessage(event: MessageEvent) {
      if (event.origin !== origin || event.source !== frame?.contentWindow) return
      try {
        const message = typeof event.data === 'string' ? JSON.parse(event.data) : event.data
        if (message?.type === 'player:ready') ready()
        if (message?.type === 'player:error') onFailure('player_error')
        if (message?.type === 'player:changeState') {
          rutubePlaying = message.data?.state === 'playing'
          rutubeTime = undefined
        }
        if (message?.type === 'player:adStart' || message?.type === 'player:adEnd') {
          rutubeAd = message.type === 'player:adStart'
          rutubeTime = undefined
        }
        const time = message.data?.time
        if (message?.type === 'player:currentTime' && rutubePlaying && !rutubeAd
            && typeof time === 'number' && Number.isFinite(time)) {
          if (rutubeTime === undefined || time < rutubeTime) rutubeTime = time
          else if (time > rutubeTime + playbackProgressSeconds) confirmPlayback()
        }
      } catch {
        // A message outside the provider's JSON protocol has no player state.
      }
    }
    if (candidate.provider === 'rutube') window.addEventListener('message', onMessage)
    else if (candidate.provider === 'youtube') {
      void loadYouTubeApi().then(api => {
        if (active) player = new api.Player(frame, {
          events: {
            onReady: ready,
            onError: ({ data }) => {
              if (active) onFailure(data === 101 || data === 150 ? 'embed_blocked' : 'player_error')
            },
            onStateChange: ({ data, target }) => {
              window.clearInterval(playbackCheck)
              if (!active || confirmed || !onPlayback || data !== 1) return
              const start = target.getCurrentTime()
              playbackCheck = window.setInterval(() => {
                if (target.getCurrentTime() > start + playbackProgressSeconds) confirmPlayback()
              }, 250)
            },
          },
        })
      }).catch(() => {
        // The iframe can still play when a browser blocks the optional scripting API.
        if (active) ready()
      })
    } else {
      frame.addEventListener('load', ready, { once: true })
    }

    return () => {
      active = false
      ready()
      window.clearInterval(playbackCheck)
      window.removeEventListener('message', onMessage)
      frame.removeEventListener('load', ready)
      // The provider destroys its iframe. Restore the React-owned node before unmount.
      if (player) {
        const parent = frame.parentNode
        const next = frame.nextSibling
        player.destroy()
        if (!frame.parentNode) parent?.insertBefore(frame, next)
      }
    }
  }, [address, candidate.provider, onFailure, onPlayback])

  if (!address) return null
  return <div className={candidate.media_type === 'video' ? 'video-frame' : 'audio-frame'}>
    <iframe ref={iframe} src={address} title={title} allow="autoplay; encrypted-media; fullscreen; picture-in-picture"
      allowFullScreen referrerPolicy="strict-origin-when-cross-origin" onError={() => onFailure('player_error')} />
  </div>
}

export function MediaState({ text, loading = false, children }: {
  text: string; loading?: boolean; children?: React.ReactNode
}) {
  return <div className="media-state" role="status">
    <div className="sound-decoration" aria-hidden="true">
      {Array.from({ length: 41 }, (_, index) =>
        <i key={index} style={{ height: `${14 + Math.abs(Math.sin(index * 2.4) * Math.cos(index * .17)) * 80}%` }} />)}
    </div>
    <div className="media-state-content">
      <span className="media-state-icon">{loading ? <LoaderCircle className="spin" /> : <Headphones />}</span>
      <p>{text}</p>
      {children}
    </div>
  </div>
}

export function EraMedia({ era, recordings, selected, onSelect, catalogError, retryCatalog }: {
  era: Era
  recordings: Recording[] | null
  selected?: Recording
  onSelect: (id: string) => void
  catalogError: string
  retryCatalog: () => void
}) {
  if (catalogError) return <MediaState text={catalogError}>
    <button className="media-retry" type="button" onClick={retryCatalog}>Обновить каталог</button>
  </MediaState>
  if (!recordings) return <MediaState text="Загружаем каталог…" loading />
  if (!selected) return <MediaState text="В каталоге нет композиций этой эпохи">
    <p className="media-hint">Выберите другую страну или год на карте.</p>
  </MediaState>
  const position = recordings.findIndex(recording => recording.recording_id === selected.recording_id)
  const next = recordings.length > 1 ? recordings[(position + 1) % recordings.length] : undefined
  return (
    <section className="era-media" aria-label="Медиаплеер">
      <div className="recording-select">
        {recordings.length > 1 && <>
          <label htmlFor="recording-select">Композиция</label>
          <select id="recording-select" value={selected.recording_id} onChange={event => onSelect(event.target.value)}>
            {recordings.map(recording => <option key={recording.recording_id} value={recording.recording_id}>
              {recording.artist} — {recording.title}
            </option>)}
          </select>
        </>}
        <span aria-live="polite">{position + 1} из {recordings.length}</span>
      </div>
      <Playback key={selected.recording_id} era={era} recording={selected}
        onNextRecording={next && (() => onSelect(next.recording_id))} />
    </section>
  )
}

function Playback({ era, recording, onNextRecording }: {
  era: Era; recording: Recording; onNextRecording?: () => void
}) {
  const [excluded, setExcluded] = useState<Provider[]>([])
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<{
    candidates: Candidate[]; tried: Provider[]; searchAvailable: boolean; error?: string
  } | null>(null)
  const [failedSource, setFailedSource] = useState('')
  const [startedSource, setStartedSource] = useState('')
  const candidate = state?.candidates[0]
  const markPlayback = useCallback(() => setStartedSource(candidate?.embed_url ?? ''), [candidate])
  const skip = useCallback((reason?: PlaybackFailure) => {
    if (!candidate || !state) return
    const provider = providerName[candidate.provider]
    setFailedSource(reason === 'embed_blocked' ? 'YouTube запретил встраивание этой записи (101/150).'
      : reason === 'not_ready' ? `${provider} не ответил вовремя.`
      : reason ? `${provider} сообщил об ошибке плеера.` : '')
    setStartedSource('')
    const tried = [...new Set([...state.tried, candidate.provider])]
    const remaining = state.candidates.slice(1)
    const alternative = remaining.find(source => source.provider !== candidate.provider)
    if (alternative) {
      setState({ ...state, tried, candidates: [alternative, ...remaining.filter(source => source !== alternative)] })
    } else if (remaining.length || !state.searchAvailable) {
      setState({ ...state, tried, candidates: remaining })
    } else {
      setState(null)
      setExcluded(previous => [...new Set([...previous, ...tried])])
    }
  }, [candidate, state])

  useEffect(() => {
    const controller = new AbortController()
    if (excluded.length === playbackOrder.length) {
      setState({ candidates: [], tried: [], searchAvailable: false })
      return
    }
    getPlayback(era, recording.recording_id, excluded, controller.signal).then(result => {
      if (controller.signal.aborted) return
      const sorted = playbackOrder.flatMap(provider => result.sources.filter(source =>
        source.provider === provider && !excluded.includes(provider)))
      setState({
        candidates: sorted.filter((source, index) => sorted.findIndex(other => other.embed_url === source.embed_url) === index),
        tried: [],
        searchAvailable: result.search_available ?? true,
      })
    }).catch(error => {
      if (!controller.signal.aborted) setState({ candidates: [], tried: [], searchAvailable: true, error: errorText(error) })
    })
    return () => controller.abort()
  }, [era, recording.recording_id, excluded, attempt])
  const retry = () => {
    setState(null)
    setExcluded([])
    setStartedSource('')
    setFailedSource('')
    setAttempt(value => value + 1)
  }

  return <>
    {candidate
      ? <ProviderFrame key={candidate.embed_url} candidate={candidate} title={`${recording.title} — ${providerName[candidate.provider]}`}
          onFailure={skip} onPlayback={markPlayback} />
      : <MediaState loading={!state} text={state?.error ?? (state
        ? 'Нет доступной записи для воспроизведения'
        : excluded.length ? 'Проверяем следующий источник…' : 'Ищем запись…')}>
        {state && <div className="media-controls">
          <button className="media-retry" type="button" onClick={retry}>
            {state.searchAvailable ? 'Повторить поиск' : 'Проверить ещё раз'}
          </button>
          {onNextRecording && <button className="media-retry" type="button" onClick={onNextRecording}>
            Следующая композиция
          </button>}
        </div>}
      </MediaState>}
    <div className="media-meta">
      <Music2 size={16} aria-hidden="true" />
      <div className="media-track"><strong>{recording.title}</strong><span>{recording.artist}</span></div>
      {candidate && <div className="media-controls">
        <a href={candidate.source_url} target="_blank" rel="noreferrer">{providerName[candidate.provider]} <ExternalLink size={12} /></a>
        <button className="icon-button" aria-label="Следующий источник" title="Следующий источник"
          onClick={() => skip()} type="button"><ArrowRightLeft size={16} /></button>
      </div>}
    </div>
    <p className="network-note" aria-live="polite">
      {candidate && (startedSource === candidate.embed_url ? 'Запуск в этом плеере подтверждён.'
        : candidate.verification === 'playback_verified' ? 'Запуск проверен ранее.'
        : candidate.verification === 'embed_confirmed' ? 'Встраивание проверено. Запуск ещё не подтверждён.'
        : 'Источник найден. Запуск ещё не подтверждён.')} {failedSource || 'Доступность зависит от региона и сети.'}
    </p>
  </>
}
