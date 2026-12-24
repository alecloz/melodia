import { useCallback, useEffect, useState } from 'react'
import { FlaskConical, Heart, MapPin } from 'lucide-react'
import { health } from './api'
import { Classics } from './Classics'
import { Account } from './Account'
import { ExpandedLab, Lab } from './Lab'
import { Map } from './Map'
import { EraMedia } from './Media'
import { useEra } from './useEra'
import { useFavorites, FavoriteButton, FavoritesWorkspace } from './Favorites'

type View = 'map' | 'lab' | 'classics' | 'favorites'

function Logo() {
  return <svg viewBox="0 0 40 40" width="31" height="31" aria-hidden="true">
    <rect x="2" y="2" width="36" height="36" rx="12" fill="currentColor" />
    <path d="M8 20h4l3-7 5 15 5-18 4 10h3" fill="none" stroke="white" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
}

export function App() {
  const [view, setView] = useState<View>('map')
  const [offline, setOffline] = useState(false)
  const [researchSession, setResearchSession] = useState(0)

  const resetResearch = useCallback(
    () => setResearchSession(session => session + 1),
    []
  )

  const state = useEra(
    view !== 'classics' && view !== 'favorites',
    researchSession
  )

  const favorites = useFavorites(researchSession)

  useEffect(() => {
    let controller: AbortController

    const check = () => {
      controller?.abort()
      controller = new AbortController()
      const { signal } = controller

      health(signal)
        .then(() => {
          if (!signal.aborted) setOffline(false)
        })
        .catch(() => {
          if (!signal.aborted) setOffline(true)
        })
    }

    check()

    const timer = window.setInterval(check, 30000)
    window.addEventListener('online', check)

    return () => {
      controller?.abort()
      clearInterval(timer)
      window.removeEventListener('online', check)
    }
  }, [])

  return <>
    <header className="site-header">
      <button
        className="brand"
        type="button"
        onClick={() => setView('map')}
        aria-label="Melodia, к карте"
      >
        <Logo />
        Melodia
      </button>

      <nav className="site-nav" aria-label="Основная навигация">
        <button
          type="button"
          className="nav-button"
          aria-current={
            view === 'map' || view === 'classics'
              ? 'page'
              : undefined
          }
          onClick={() => setView('map')}
        >
          <MapPin /> Карта
        </button>

        <button
          type="button"
          className="nav-button"
          aria-current={view === 'favorites' ? 'page' : undefined}
          onClick={() => setView('favorites')}
        >
          <Heart /> Избранное
        </button>

        <button
          type="button"
          className="nav-button"
          aria-current={view === 'lab' ? 'page' : undefined}
          onClick={() => setView('lab')}
        >
          <FlaskConical /> AI Lab
        </button>
      </nav>

      <div className="site-tools">
        {offline && (
          <span className="offline" role="status">
            Сервер недоступен
          </span>
        )}

        <span className="nav-divider" aria-hidden="true" />

        <Account onSessionChange={resetResearch} />
      </div>
    </header>

    <main className={`workspace ${view === 'lab' ? 'lab-workspace' : view === 'map' ? 'map-split-workspace' : ''}`}>

      {view === 'favorites' ? (
        <FavoritesWorkspace
          key={researchSession}
          favorites={favorites}
        />
      ) : view === 'classics' ? (
        <Classics
          onBack={() => setView('map')}
          session={researchSession}
        />
      ) : view === 'map' ? (
        <>
          <Map
            era={state.era}
            onChoose={state.choose}
            onRandom={state.chooseRandom}
            randomBusy={state.randomBusy}
            randomError={state.randomError}
            onClassics={() => setView('classics')}
          />
          <section className="panel split-player-panel">
            <EraMedia
                key={`${state.era.country_key}-${state.era.year}`}
                era={state.era}
                recordings={state.recordings}
                selected={state.selected}
                onSelect={state.setRecordingId}
                catalogError={state.catalogError}
                retryCatalog={state.retryCatalog}
                favoriteAction={
                  state.selected && (
                    <FavoriteButton
                      recordingId={state.selected.recording_id}
                      favorites={favorites}
                    />
                  )
                }
                favoriteError={favorites.error}
              />
          </section>

          <Lab
            subject={state.era}
            investigation={state.investigation}
            current={state.selected}
            cancel={state.cancelResearch}
            mediaOnly={false}
            research={state.requestResearch}
            media={null}
          />
        </>
      ) : (
        <>
          <ExpandedLab
            era={state.era}
            onCacheCleared={state.resetCache}
            investigation={state.investigation}
            cancel={state.cancelResearch}
            research={state.requestResearch}
          />

          <section className="panel lab-christmas-panel">
            <img
              src="/christmas-tree.svg"
              alt="Christmas tree"
            />
          </section>
        </>
      )}

    </main>
  </>
}