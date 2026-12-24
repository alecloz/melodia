import { useEffect, useMemo, useState } from 'react'
import { Heart, Music2, Play } from 'lucide-react'
import type { Country } from './api'
import { Playback, MediaState } from './Media'

export type Favorite = {
  recording_id: string
  title: string
  artist: string
  country_key: Country
  year: number
}

export function useFavorites(session: number) {
  const [items, setItems] = useState<Favorite[]>([])
  const [authorized, setAuthorized] = useState(false)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)

  useEffect(() => {
    const controller = new AbortController()

    setItems([])
    setAuthorized(false)
    setLoading(true)
    setError('')

    async function load() {
      try {
        const response = await fetch('/api/favorites', {
          credentials: 'same-origin',
          cache: 'no-store',
          signal: controller.signal,
        })

        if (controller.signal.aborted) return
        if (response.status === 401) return

        if (!response.ok) {
          throw new Error('Favorites request failed')
        }

        const data = await response.json()

        if (!controller.signal.aborted) {
          setItems(data.favorites)
          setAuthorized(true)
        }
      } catch {
        if (!controller.signal.aborted) {
          setError('Не удалось загрузить избранное.')
        }
      } finally {
        if (!controller.signal.aborted) setLoading(false)
      }
    }

    void load()
    return () => controller.abort()
  }, [session, revision])

  async function toggle(recordingId: string) {
    if (!authorized || busy || loading) return

    setBusy(true)
    setError('')

    try {
      const exists = items.some(
        item => item.recording_id === recordingId
      )

      const response = await fetch(
        '/api/favorites/' + encodeURIComponent(recordingId),
        {
          method: exists ? 'DELETE' : 'PUT',
          credentials: 'same-origin',
        }
      )

      if (response.status === 401) {
        setAuthorized(false)
        setItems([])
        return
      }

      if (!response.ok) {
        throw new Error('Favorite update failed')
      }

      setRevision(value => value + 1)
    } catch {
      setError('Не удалось изменить избранное.')
    } finally {
      setBusy(false)
    }
  }

  return {
    items, authorized, loading, busy, error, toggle,
    retry: () => setRevision(value => value + 1),
  }
}

export type FavoritesState = ReturnType<typeof useFavorites>

export function FavoriteButton({
  recordingId, favorites,
}: {
  recordingId: string
  favorites: FavoritesState
}) {
  const selected = favorites.items.some(
    item => item.recording_id === recordingId
  )

  const label = !favorites.authorized
    ? 'Войдите через Google, чтобы сохранить композицию'
    : selected
      ? 'Удалить из избранного'
      : 'Добавить в избранное'

  return <button
    type="button"
    className={'favorite-button' + (selected ? ' selected' : '')}
    aria-label={label}
    aria-pressed={selected}
    title={label}
    disabled={!favorites.authorized || favorites.loading || favorites.busy}
    onClick={() => void favorites.toggle(recordingId)}
  >
    <Heart size={20} fill={selected ? 'currentColor' : 'none'} />
  </button>
}

function countryName(item: Favorite) {
  if (item.country_key === 'RU') {
    return item.year < 1992 ? 'СССР' : 'Россия'
  }

  return item.country_key === 'US' ? 'США' : 'Великобритания'
}

export function FavoritesPanel({
  favorites, selectedId, onSelect,
}: {
  favorites: FavoritesState
  selectedId?: string
  onSelect: (item: Favorite) => void
}) {
  return <section className="favorites-panel">
    <h2>Избранное</h2>

    {favorites.error && <div role="alert">
      <p>{favorites.error}</p>
      <button type="button" onClick={favorites.retry}>
        Повторить
      </button>
    </div>}

    {favorites.loading
      ? <p role="status">Загружаем избранное...</p>
      : !favorites.authorized
        ? <p>Войдите через Google, чтобы сохранять композиции.</p>
        : favorites.items.length === 0
          ? <p>Здесь появятся ваши любимые композиции.</p>
          : <div className="favorites-list">
            {favorites.items.map(item =>
              <div className={'favorite-row' + (selectedId === item.recording_id ? ' active' : '')}
                key={item.recording_id}>
                <button type="button" className="favorite-track"
                  aria-pressed={selectedId === item.recording_id}
                  aria-label={`Выбрать ${item.artist} — ${item.title}`}
                  onClick={() => onSelect(item)}>
                  {selectedId === item.recording_id ? <Play size={22} /> : <Music2 size={22} />}
                  <span className="favorite-info">
                    <strong>{item.title}</strong>
                    <span>{item.artist}</span>
                    <small>{countryName(item)} · {item.year}</small>
                  </span>
                </button>
                <FavoriteButton
                  recordingId={item.recording_id}
                  favorites={favorites}
                />
              </div>
            )}
          </div>}
  </section>
}


const ignorePlaybackStatus = (_id: string) => {}

export function FavoritesWorkspace({
  favorites,
}: {
  favorites: FavoritesState
}) {
  const [selected, setSelected] = useState<Favorite | null>(null)

  const era = useMemo(() => selected ? {
    country_key: selected.country_key,
    year: selected.year,
  } : null, [selected])

  useEffect(() => {
    if (!favorites.loading && !favorites.authorized) {
      setSelected(null)
    }
  }, [favorites.loading, favorites.authorized])

  return <>
    <FavoritesPanel
      favorites={favorites}
      selectedId={selected?.recording_id}
      onSelect={setSelected}
    />

    <section className="panel favorites-player-panel"
      aria-label="Плеер избранного">

      {selected && era ? <>
        <header className="favorites-now-playing">
          <h2>{selected.title}</h2>
          <p>{selected.artist} · {countryName(selected)} · {selected.year}</p>
        </header>

        <Playback
          key={`${selected.country_key}-${selected.year}-${selected.recording_id}`}
          era={era}
          recording={selected}
          onExhausted={ignorePlaybackStatus}
          onSourceFound={ignorePlaybackStatus}
          favoriteAction={<FavoriteButton
            recordingId={selected.recording_id}
            favorites={favorites}
          />}
          favoriteError={favorites.error}
        />
      </> : <MediaState text="Выберите композицию из избранного" />}

      <div className="favorites-santa" aria-hidden="true">
        <img src="/santa-ball.svg" alt="" />
      </div>
    </section>
  </>
}
