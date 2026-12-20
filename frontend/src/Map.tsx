import { useRef, useState } from 'react'
import { Award, LoaderCircle, Shuffle } from 'lucide-react'
import type { Country, Era } from './api'
import { countryName } from './labels'
import geography from './geography.json'

const years = Array.from({ length: 61 }, (_, index) => 1960 + index)
const countries: Country[] = ['US', 'ENGLAND', 'RU']
const movementKeys = new Set(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End', 'PageUp', 'PageDown'])

type Props = {
  era: Era
  onChoose: (era: Era) => void
  onRandom: () => void
  randomBusy: boolean
  randomError: string
  onClassics: () => void
}

export function Map({ era, onChoose, onRandom, randomBusy, randomError, onClassics }: Props) {
  const [preview, setPreview] = useState<number | null>(null)
  const choosing = useRef(false)
  const year = preview ?? era.year
  const historical = year <= 1991
  const transition = year === 1991
  const active = (country: Country) => country === era.country_key ? 'selected' : 'available'
  const selectCountry = (country_key: Country) => {
    choosing.current = false
    setPreview(null)
    onChoose({ country_key, year })
  }
  const finishYear = (value: string) => {
    if (!choosing.current) return
    choosing.current = false
    setPreview(null)
    onChoose({ ...era, year: Number(value) })
  }
  const openClassics = () => {
    setPreview(null)
    onClassics()
  }

  return (
    <section className="panel map-panel" aria-labelledby="era-title">
      <header className="map-header">
        <div>
          <p className="eyebrow">Музыкальная карта</p>
          <h1 id="era-title">{countryName(era.country_key, year)} <span>•</span> {year}</h1>
          <p className="map-subtitle">Музыка, культура и контекст эпохи</p>
        </div>
        <div className="map-actions">
          <button type="button" className="outline-button" disabled={randomBusy} onClick={onRandom}>
            {randomBusy ? <LoaderCircle className="spin" /> : <Shuffle />} Случайная эпоха
          </button>
          <button type="button" className="outline-button" onClick={openClassics}><Award /> Вечная классика</button>
        </div>
      </header>
      {randomError && <p className="inline-error" role="alert">{randomError}</p>}
      <div className="map-canvas">
        <div className="world">
          <svg viewBox="0 0 1000 510" aria-hidden="true">
            <defs>
              <linearGradient id="country-light" x1="25%" x2="75%" y1="100%" y2="0%">
                <stop stopColor="#92d7a4" /><stop offset="1" stopColor="#54bd83" />
              </linearGradient>
              <linearGradient id="country-strong" x1="20%" x2="80%" y1="100%" y2="0%">
                <stop stopColor="#75cc91" /><stop offset="1" stopColor="#1f9c73" />
              </linearGradient>
            </defs>
            <g fillRule="evenodd">
              {geography.neutral.map((country, index) => (
                (!historical || !country.historical) && <path key={index} d={country.path} className="neutral" />
              ))}
              <path className={`country ${active('US')}`} d={geography.regions.US} onClick={() => selectCountry('US')} />
              <path className={`country ${active('ENGLAND')}`} d={geography.regions.ENGLAND} onClick={() => selectCountry('ENGLAND')} />
              <path className={`country ${transition ? 'transition' : active('RU')}`}
                d={historical ? geography.regions.USSR : geography.regions.RU} onClick={() => selectCountry('RU')} />
              {transition && <path className={`country ${active('RU')}`} d={geography.regions.RU} onClick={() => selectCountry('RU')} />}
            </g>
          </svg>
          {countries.map(country => (
            <button type="button" key={country} className={`map-pin ${active(country)}`}
              style={{ left: `${geography.markers[country][0] / 10}%`, top: `${geography.markers[country][1] / 5.1}%` }}
              aria-pressed={country === era.country_key} onClick={() => selectCountry(country)}>
              <span className="pin-dot" /><span className="pin-label">{countryName(country, year)}</span>
            </button>
          ))}
        </div>
        <div className="map-legend">
          {transition && <div className="transition-label">
            <span><i />СССР до распада</span><span><i />Россия после перехода</span>
          </div>}
          <a href="https://www.naturalearthdata.com/about/terms-of-use/" target="_blank" rel="noreferrer">Геоданные Natural Earth · public domain</a>
        </div>
      </div>
      <div className="timeline">
        <div className="ruler">
          <div className="ruler-years" aria-hidden="true">
            {years.map(value => (
              <span key={value} className={value % 10 === 0 ? 'decade' : ''}>
                {value % 10 === 0 && <span>{value}</span>}
              </span>
            ))}
          </div>
          <div className="year-pin" aria-hidden="true" style={{ left: `${((year - 1960) / 60) * 100}%` }}>
            <span>{year}</span>
          </div>
          <input type="range" min="1960" max="2020" step="1" value={year} aria-label="Год эпохи"
            onPointerDown={event => {
              choosing.current = true
              event.currentTarget.setPointerCapture?.(event.pointerId)
            }}
            onPointerUp={event => finishYear(event.currentTarget.value)}
            onPointerCancel={() => { choosing.current = false; setPreview(null) }}
            onKeyDown={event => { if (movementKeys.has(event.key)) choosing.current = true }}
            onKeyUp={event => { if (movementKeys.has(event.key)) finishYear(event.currentTarget.value) }}
            onBlur={event => finishYear(event.currentTarget.value)}
            onChange={event => {
              const next = Number(event.currentTarget.value)
              if (choosing.current) setPreview(next)
              else onChoose({ ...era, year: next })
            }} />
        </div>
      </div>
    </section>
  )
}
