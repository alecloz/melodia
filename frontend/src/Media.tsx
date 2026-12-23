import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowRightLeft, ExternalLink, Headphones, LoaderCircle, Music2, RefreshCw } from 'lucide-react'
import type { Candidate, Era, Provider, Recording } from './api'
import { errorText, getPlayback } from './api'

const providerName: Record<Provider, string> = {
  yandex: 'Яндекс Музыка',
  zvuk: 'Звук',
  local: 'Локальная библиотека',
  bandcamp: 'Bandcamp',
  rutube: 'RUTUBE',
  youtube: 'YouTube',
}
const playbackOrder: Provider[] = ['yandex', 'zvuk', 'local', 'bandcamp', 'rutube', 'youtube']
const playbackProgressSeconds = 0.75
type PlaybackFailure = 'player_error' | 'not_ready' | `youtube_${number}`
const youtubeErrors: Record<string, string> = {
  youtube_2: 'YouTube отклонил идентификатор видео (2).',
  youtube_5: 'YouTube не смог воспроизвести видео в HTML5 (5).',
  youtube_100: 'Видео удалено или закрыто (100).',
  youtube_101: 'Владелец запретил встраивание видео (101).',
  youtube_150: 'Владелец запретил встраивание видео (150).',
  youtube_153: 'YouTube не получил идентификатор сайта (153).',
}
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

function embedAddress(candidate: Candidate, resume: boolean): string | undefined {
  try {
    if (candidate.provider === 'local') {
      if (!/^\/api\/music\/local\/[a-z0-9-]+\.mp3$/.test(candidate.embed_url)) return
      return candidate.embed_url
    }
    const url = new URL(candidate.embed_url)
    const expected = {
      yandex: ['music.yandex.ru', '/iframe/track/'],
      zvuk: ['zvuk.com', '/embed/track'],
      bandcamp: ['bandcamp.com', '/EmbeddedPlayer/'],
      rutube: ['rutube.ru', '/play/embed/'],
      youtube: ['www.youtube.com', '/embed/'],
    }
    const [host, path] = expected[candidate.provider]
    if (url.protocol !== 'https:' || url.host !== host || url.username || url.password || !url.pathname.startsWith(path)) return
    if (candidate.provider === 'yandex' &&
        !/^\/iframe\/track\/\d+\/\d+$/.test(url.pathname)) return
    if (candidate.provider === 'zvuk' &&
        (url.pathname !== '/embed/track' ||
         !/^\d+$/.test(url.searchParams.get('id') ?? ''))) return
    if (candidate.provider === 'youtube') {
      if (!/^\/embed\/[A-Za-z0-9_-]{11}$/.test(url.pathname)) return
      url.searchParams.set('enablejsapi', '1')
      url.searchParams.set('origin', window.location.origin)
      url.searchParams.set('playsinline', '1')
      if (resume) url.searchParams.set('autoplay', '1')
    }
    return url.href
  } catch {
    return undefined
  }
}

export function ProviderFrame({ candidate, title, onFailure, onPlayback, resume = false }: {
  candidate: Candidate; title: string; onFailure: (reason?: PlaybackFailure) => void; onPlayback?: () => void
  resume?: boolean
}) {
  const iframe = useRef<HTMLIFrameElement>(null)
  const address = embedAddress(candidate, resume)
  useEffect(() => {
    if (candidate.provider === 'local') {
      if (!address) onFailure()
      return
    }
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
              if (active) onFailure(`youtube_${data}`)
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
        if (active) onFailure('not_ready')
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

  if (candidate.provider === 'local') {
    return <div className="audio-frame provider-local">
      <audio
        src={address}
        controls
        preload="metadata"
        aria-label={title}
        onTimeUpdate={event => {
          if (!event.currentTarget.paused &&
              event.currentTarget.currentTime > playbackProgressSeconds) {
            onPlayback?.()
          }
        }}
        onError={() => onFailure('player_error')}
      />
    </div>
  }
  return <div className={`${candidate.media_type === 'video' ? 'video-frame' : 'audio-frame'} provider-${candidate.provider}`}>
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
  const [unavailable, setUnavailable] = useState<Set<string>>(() => new Set())
  const markUnavailable = useCallback((id: string) => {
    setUnavailable(previous => previous.has(id) ? previous : new Set(previous).add(id))
  }, [])
  const clearUnavailable = useCallback((id: string) => {
    setUnavailable(previous => {
      if (!previous.has(id)) return previous
      const next = new Set(previous)
      next.delete(id)
      return next
    })
  }, [])
  if (catalogError) return <MediaState text={catalogError}>
    <button className="media-retry" type="button" onClick={retryCatalog}>Обновить каталог</button>
  </MediaState>
  if (!recordings) return <MediaState text="Загружаем каталог…" loading />
  if (!selected) return <MediaState text="В каталоге нет композиций этой эпохи">
    <p className="media-hint">Выберите другую страну или год на карте.</p>
  </MediaState>
  const position = recordings.findIndex(recording => recording.recording_id === selected.recording_id)
  return (
    <section className="era-media" aria-label="Медиаплеер">
      <div className="recording-select">
        {recordings.length > 1 && <>
          <label htmlFor="recording-select">Композиция</label>
          <select id="recording-select" value={selected.recording_id} onChange={event => onSelect(event.target.value)}>
            {recordings.map(recording => <option key={recording.recording_id} value={recording.recording_id}>
              {recording.artist} — {recording.title}{unavailable.has(recording.recording_id) && ' · Источник недоступен'}
            </option>)}
          </select>
        </>}
        <span aria-live="polite">{position + 1} из {recordings.length}</span>
      </div>
      <Playback key={selected.recording_id} era={era} recording={selected}
        onExhausted={markUnavailable} onSourceFound={clearUnavailable} />
    </section>
  )
}

function Playback({ era, recording, onExhausted, onSourceFound }: {
  era: Era; recording: Recording; onExhausted: (id: string) => void
  onSourceFound: (id: string) => void
}) {
  const [excluded, setExcluded] = useState<Provider[]>([])
  const [attempt, setAttempt] = useState(0)
  const [state, setState] = useState<{
    candidates: Candidate[]; tried: Provider[]; searchAvailable: boolean; saved?: boolean; error?: string
  } | null>(null)
  const failed = useRef(new Set<string>())
  const [failedSource, setFailedSource] = useState('')
  const [startedSource, setStartedSource] = useState('')
  const [playerRevision, setPlayerRevision] = useState(0)
  const automaticRetries = useRef(new Set<string>())
  const started = useRef('')
  const [resume, setResume] = useState(false)
  const candidate = state?.candidates[0]
  const markPlayback = useCallback(() => {
    started.current = candidate?.embed_url ?? ''
    setStartedSource(started.current)
    setFailedSource('')
  }, [candidate])
  const skip = useCallback((reason?: PlaybackFailure) => {
    if (!candidate || !state) return
    const provider = providerName[candidate.provider]
    failed.current.add(candidate.embed_url)
    if (started.current === candidate.embed_url) setResume(true)
    started.current = ''
    setFailedSource(reason ? youtubeErrors[reason] ?? (reason === 'not_ready'
      ? `${provider} не ответил вовремя.` : `${provider} сообщил об ошибке плеера.`) : '')
    setStartedSource('')
    const tried = [...new Set([...state.tried, candidate.provider])]
    const remaining = state.candidates.slice(1)
    if (failed.current.size >= 30) {
      setState({ ...state, tried, candidates: [], searchAvailable: false })
    } else if (remaining.length || !state.searchAvailable) {
      setState({ ...state, tried, candidates: remaining })
    } else {
      setState(null)
      setAttempt(previous => previous + 1)
    }
  }, [candidate, state])

  const reloadPlayer = useCallback(() => {
    if (!candidate) return
    started.current = ''
    setStartedSource('')
    setResume(false)
    setFailedSource('')
    setPlayerRevision(value => value + 1)
  }, [candidate])

  const handlePlayerFailure = useCallback((reason?: PlaybackFailure) => {
    if (!candidate) return

    if (!automaticRetries.current.has(candidate.embed_url)) {
      automaticRetries.current.add(candidate.embed_url)
      reloadPlayer()
      setFailedSource('Повторная загрузка плеера…')
      return
    }

    skip(reason ?? 'player_error')
  }, [candidate, reloadPlayer, skip])

  useEffect(() => {
    const controller = new AbortController()
    if (excluded.length === playbackOrder.length) {
      setState({ candidates: [], tried: [], searchAvailable: false })
      return
    }
    getPlayback(era, recording.recording_id, excluded, controller.signal, [...failed.current].slice(-30)).then(result => {
      if (controller.signal.aborted) return
      const sorted = result.sources.filter(source => !excluded.includes(source.provider) &&
        !failed.current.has(source.embed_url))
      setState({
        candidates: sorted.filter((source, index) => sorted.findIndex(other => other.embed_url === source.embed_url) === index),
        tried: [],
        searchAvailable: result.search_available ?? true,
        saved: result.saved_sources,
      })
    }).catch(error => {
      if (!controller.signal.aborted) setState({ candidates: [], tried: [], searchAvailable: true, error: errorText(error) })
    })
    return () => controller.abort()
  }, [era, recording.recording_id, excluded, attempt])
  useEffect(() => {
    if (candidate) onSourceFound(recording.recording_id)
    else if (state && !state.error) onExhausted(recording.recording_id)
  }, [state, candidate, onExhausted, onSourceFound, recording.recording_id])
  const retry = () => {
    setState(null)
    setExcluded([])
    started.current = ''
    setStartedSource('')
    setFailedSource('')
    failed.current.clear()
    automaticRetries.current.clear()
    setPlayerRevision(0)
    setResume(false)
    setAttempt(value => value + 1)
  }

  return <>
    {candidate
      ? <ProviderFrame key={`${candidate.embed_url}:${playerRevision}`} candidate={candidate} title={`${recording.title} — ${providerName[candidate.provider]}`}
          onFailure={handlePlayerFailure} onPlayback={markPlayback} resume={resume} />
      : <MediaState loading={!state} text={state?.error ?? (state
        ? 'Доступные источники исчерпаны'
        : excluded.length ? 'Проверяем следующий источник…' : 'Ищем запись…')}>
        {state && <div className="media-controls">

          <button className="media-retry" type="button" onClick={retry}>
            Повторить поиск
          </button>
        </div>}
      </MediaState>}
    <div className="media-meta">
      <Music2 size={16} aria-hidden="true" />
      <div className="media-track"><strong>{recording.title}</strong><span>{recording.artist}</span></div>
      {candidate && <div className="media-controls">
        {candidate.provider === 'local'
          ? <span>{providerName[candidate.provider]}</span>
          : <a href={candidate.source_url} target="_blank" rel="noopener">{providerName[candidate.provider]} <ExternalLink size={12} /></a>}
        <button className="icon-button"
          aria-label="Перезагрузить плеер"
          title="Перезагрузить плеер"
          onClick={() => {
            automaticRetries.current.delete(candidate.embed_url)
            reloadPlayer()
          }}
          type="button"><RefreshCw size={16} /></button>
        <button className="icon-button" aria-label="Следующий источник" title="Следующий источник"
          onClick={() => skip()} type="button"><ArrowRightLeft size={16} /></button>
      </div>}
    </div>
    <p className="network-note" aria-live="polite">
      {candidate && (startedSource === candidate.embed_url ? 'Запуск в этом плеере подтверждён.'
        : candidate.verification === 'playback_verified' ? 'Запуск проверен ранее.'
        : candidate.verification === 'embed_confirmed' ? 'Встраивание проверено. Запуск ещё не подтверждён.'
        : 'Источник найден. Запуск ещё не подтверждён.')} {failedSource || (candidate?.provider === 'local'
          ? 'Воспроизведение из локальной библиотеки.'
          : 'Без подписки воспроизведение может ограничиваться 30 секундами.')}
    </p>
  </>
}
