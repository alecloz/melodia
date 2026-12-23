import { useCallback, useMemo, useState } from 'react'
import { ArrowLeft, ChevronRight, Music2 } from 'lucide-react'
import { classics, classicalParts } from './classicalCatalog'
import type { ClassicalWork } from './classicalCatalog'
import { MediaState, ProviderFrame } from './Media'
import { Lab } from './Lab'
import { useInvestigation } from './useInvestigation'

export function Classics({ onBack, session }: { onBack: () => void; session: number }) {
  const [selected, setSelected] = useState(classics[0])
  const query = useMemo(() => ({ work_id: selected.id }), [selected.id])
  const { investigation, cancelResearch, requestResearch } = useInvestigation(query, { session })
  const composers = [...new Set(classics.map(work => work.composer))]
  return <>
    <section className="panel classics-panel">
      <button className="outline-button" type="button" onClick={onBack}><ArrowLeft size={17} /> К карте</button>
      <h1>Вечная классика</h1>
      {composers.map(composer => <section key={composer} className="composer">
        <h2>{composer}</h2>
        <ul>{classics.filter(work => work.composer === composer).map(work =>
          <li key={work.id}><button type="button" onClick={() => setSelected(work)} aria-pressed={work.id === selected.id}>
            <Music2 size={17} /><strong>{work.title}</strong><span>{work.period ?? work.year}</span><ChevronRight size={16} />
          </button></li>)}</ul>
      </section>)}
    </section>
    <Lab subject={selected} investigation={investigation} cancel={cancelResearch} research={requestResearch}
      media={<ClassicalMedia key={selected.id} work={selected} />} />
  </>
}

const classicalYouTubeEnabled = false

function ClassicalMedia({ work }: { work: ClassicalWork }) {
  const [failed, setFailed] = useState(false)
  const [index, setIndex] = useState(0)
  const onFailure = useCallback(() => setFailed(true), [])
  const parts = classicalParts(work)
  const recording = parts[index]
  if (!recording) return <MediaState text="Нет доступной записи" />
  const coverage = parts.length > 1 ? `Доступны все ${parts.length} части`
    : work.id === 'overture1812' ? 'Полная увертюра' : 'Неполная запись · доступен фрагмент'
  return <section className="classical-media" aria-label="Запись произведения">
    <div className="classical-track">
      {parts.length > 1 ? <label>Часть произведения
        <select aria-label="Часть произведения" value={index} onChange={event => {
          setFailed(false)
          setIndex(Number(event.target.value))
        }}>
          {parts.map((part, partIndex) => <option key={part.title} value={partIndex}>{part.title}</option>)}
        </select>
      </label> : <strong>{recording.title}</strong>}
      <span>{coverage}</span>
    </div>
    {failed ? <MediaState text="Не удалось загрузить запись">
      <button type="button" className="media-retry" onClick={() => setFailed(false)}>Повторить</button>
    </MediaState> : recording.audio
      ? <audio key={recording.audio} controls preload="none" src={recording.audio} onError={onFailure} aria-label={work.title} />
      : classicalYouTubeEnabled ? <ProviderFrame candidate={{ provider: 'youtube', media_type: 'video',
        embed_url: `https://www.youtube.com/embed/${recording.youtube}`, source_url: recording.source.url }}
        title={work.title} onFailure={onFailure} />
      : <MediaState text="Этот источник временно отключён" />}
    <p>{recording.credit} · <a href={recording.source.url} target="_blank" rel="noreferrer">{recording.source.title}</a>
      {recording.license && <> · <a href={recording.license.url} target="_blank" rel="noreferrer">{recording.license.title}</a></>}
    </p>
  </section>
}
