import { useEffect, useMemo, useRef, useState } from 'react'
import type { Era, Recording } from './api'
import { errorText, getCatalog, getEras } from './api'

import { useInvestigation } from './useInvestigation'

const initialEra: Era = { country_key: 'RU', year: 1988 }
const ERA_STORAGE_KEY = 'melodia.selected-era.v1'

function restoreEra(): Era {
  try {
    const raw = localStorage.getItem(ERA_STORAGE_KEY)
    if (!raw) return initialEra

    const saved = JSON.parse(raw)

    if (
      saved &&
      ['RU', 'US', 'ENGLAND'].includes(saved.country_key) &&
      Number.isInteger(saved.year) &&
      saved.year >= 1980 &&
      saved.year <= 2020
    ) {
      return {
        country_key: saved.country_key,
        year: saved.year,
      }
    }
  } catch {
    // Storage may be unavailable or corrupted.
  }

  return initialEra
}

function persistEra(era: Era) {
  try {
    localStorage.setItem(ERA_STORAGE_KEY, JSON.stringify(era))
  } catch {
    // Storage failure must not prevent navigation.
  }
}
const sameEra = (a: Era, b: Era) => a.country_key === b.country_key && a.year === b.year

export function useEra(researchEnabled = true, session = 0) {
  const [era, setEra] = useState<Era>(restoreEra)
  const [recordings, setRecordings] = useState<Recording[] | null>(null)
  const [recordingId, setRecordingId] = useState('')
  const [catalogError, setCatalogError] = useState('')
  const [catalogAttempt, setCatalogAttempt] = useState(0)
  const selected = recordings?.find(record => record.recording_id === recordingId) ?? recordings?.[0]
  const focus = selected?.recording_id
  const catalogReady = recordings !== null || catalogError !== ''
  const query = useMemo(() => {
    if (!catalogReady) return null
    return focus ? { ...era, recording_id: focus } : era
  }, [era, focus, catalogReady])
  const { investigation, cancelResearch, requestResearch, resetCache } = useInvestigation(researchEnabled ? query : null, {
    reuse: true, session,
  })
  const [randomBusy, setRandomBusy] = useState(false)
  const [randomError, setRandomError] = useState('')
  const catalog = useRef<AbortController | null>(null)
  const random = useRef<AbortController | null>(null)

  function choose(next: Era) {
    random.current?.abort()
    setRandomBusy(false)
    setRandomError('')
    if (sameEra(era, next)) return
    catalog.current?.abort()
    setRecordings(null)
    setRecordingId('')
    setCatalogError('')
    persistEra(next)
    setEra(next)
  }

  useEffect(() => {
    const controller = new AbortController()
    catalog.current = controller
    getCatalog(era, controller.signal).then(result => {
      if (!controller.signal.aborted) setRecordings(result.recordings)
    }).catch(error => {
      if (!controller.signal.aborted) setCatalogError(errorText(error))
    })
    return () => controller.abort()
  }, [era, catalogAttempt])

  useEffect(() => () => random.current?.abort(), [])

  async function chooseRandom() {
    random.current?.abort()
    const controller = new AbortController()
    random.current = controller
    setRandomBusy(true)
    setRandomError('')
    try {
      const eras = await getEras(controller.signal)
      if (controller.signal.aborted) return
      const other = eras.filter(candidate => !sameEra(candidate, era))
      const options = other.length ? other : eras
      if (!options.length) {
        setRandomError('В каталоге пока нет музыкальных эпох.')
        return
      }
      const next = options[Math.floor(Math.random() * options.length)]
      choose(next)
    } catch (error) {
      if (!controller.signal.aborted) setRandomError(errorText(error))
    } finally {
      if (!controller.signal.aborted) setRandomBusy(false)
    }
  }

  function retryCatalog() {
    setCatalogError('')
    setCatalogAttempt(value => value + 1)
  }

  function chooseRecording(id: string) {
    if (id === focus) return
    setRecordingId(id)
  }

  return {
    era, recordings, selected,
    catalogError, investigation, randomBusy, randomError, choose, chooseRandom,
    setRecordingId: chooseRecording, cancelResearch, retryCatalog, requestResearch, resetCache,
  }
}
