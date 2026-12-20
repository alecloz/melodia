type Link = { title: string; url: string }
type ClassicalPart = {
  audio?: string
  youtube?: string
  title: string
  credit: string
  source: Link
  license?: Link
}

export type ClassicalWork = {
  id: string
  composer: string
  title: string
  year: number
  period?: string
  country: string
  summary: string
  sources: Link[]
  recording?: ClassicalPart
}

const beethoven = 'Людвиг ван Бетховен'
const mozart = 'Вольфганг Амадей Моцарт'
const tchaikovsky = 'Пётр Ильич Чайковский'
const habsburg = 'Габсбургская монархия'
const russianEmpire = 'Российская империя'
const habsburgSource = { title: 'Die Welt der Habsburger · Австрийская империя', url: 'https://www.habsburger.net/en/chapter/franz-i-and-austrian-empire' }
const license = (title: string, path: string): Link => ({ title, url: `https://creativecommons.org/${path}/` })

function commons(path: string, title: string, credit: string, rights: Link): ClassicalPart {
  return {
    audio: `https://upload.wikimedia.org/wikipedia/commons/${path}`, title, credit,
    source: { title: 'Wikimedia Commons', url: `https://commons.wikimedia.org/wiki/File:${path.split('/').at(-1)}` },
    license: rights,
  }
}

export const classics: ClassicalWork[] = [
  {
    id: 'moonlight', composer: beethoven, title: 'Соната № 14 «Лунная»', year: 1801, country: habsburg,
    summary: 'Бетховен завершил сонату до-диез минор, op. 27 № 2, в 1801 году. Название «Лунная» появилось позднее: писатель Людвиг Рельштаб сравнил первую часть с лодкой на озере в лунном свете.',
    sources: [{ title: 'Beethoven-Haus Bonn · Лунная соната', url: 'https://internet.beethoven.de/en/exhibition/beethoven-on-postage-stamps/' }, habsburgSource],
    recording: commons('f/f0/Moonlight.ogg', 'I. Adagio sostenuto', 'Juan Felipe Arjona', license('CC BY 2.5', 'licenses/by/2.5')),
  },
  {
    id: 'eroica', composer: beethoven, title: 'Симфония № 3 «Героическая»', year: 1804, period: '1803–1804', country: habsburg,
    summary: 'Бетховен работал над симфонией ми-бемоль мажор, op. 55, в 1803 году и внёс последние правки в начале 1804-го. Для финала он использовал тему из своего балета «Творения Прометея».',
    sources: [
      { title: 'Eastman School of Music · Симфония № 3', url: 'https://www.esm.rochester.edu/beethoven/symphony-no-3/' },
      { title: 'Cambridge University Press · Хронология', url: 'https://api.pageplace.de/preview/DT0400.9781108534123_A45554115/preview-9781108534123_A45554115.pdf#page=20' }, habsburgSource,
    ],
    recording: commons('d/da/Beethoven_SymphonyNo.3Eroica_LudwigVanBeethoven-SymphonyNo.3InEFlatMajorEroicaOp.55-01-AllegroConBrio.ogg',
      'I. Allegro con brio', 'Czech National Symphony Orchestra / Musopen', license('Public Domain Mark 1.0', 'publicdomain/mark/1.0')),
  },
  {
    id: 'fifth', composer: beethoven, title: 'Симфония № 5 до минор', year: 1808, country: 'Австрийская империя',
    summary: 'Бетховен начал эскизы симфонии, op. 67, в 1804 году и закончил партитуру в 1808-м. Премьера состоялась в венском театре Ан дер Вин в декабре 1808 года.',
    sources: [{ title: 'Eastman School of Music · Симфония № 5', url: 'https://www.esm.rochester.edu/beethoven/symphony-no-5/' }, habsburgSource],
    recording: commons('e/e6/Ludwig_van_Beethoven_-_symphony_no._5_in_c_minor,_op._67_-_i._allegro_con_brio.ogg',
      'I. Allegro con brio', 'Musopen', license('Public Domain Mark 1.0', 'publicdomain/mark/1.0')),
  },
  {
    id: 'nachtmusik', composer: mozart, title: 'Маленькая ночная серенада', year: 1787, country: habsburg,
    summary: 'Моцарт написал струнную серенаду соль мажор, K. 525, в Вене в 1787 году. Известная сегодня версия состоит из четырёх частей, включая романc и менуэт.',
    sources: [{ title: 'New Jersey Symphony · Маленькая ночная серенада', url: 'https://www.njsymphony.org/program_notes/detail/programs-notes---xian-conducts-mozart' }, habsburgSource],
    recording: commons('2/24/Mozart_-_Eine_kleine_Nachtmusik_-_1._Allegro.ogg',
      'I. Allegro', 'Advent Chamber Orchestra', license('CC BY-SA 2.0', 'licenses/by-sa/2.0')),
  },
  {
    id: 'symphony40', composer: mozart, title: 'Симфония № 40 соль минор', year: 1788, country: habsburg,
    summary: 'Симфония K. 550 входит в цикл из трёх симфоний, написанных Моцартом летом 1788 года. В поздней версии партитуры появились партии кларнетов.',
    sources: [{ title: 'Фонд Моцартеум · Каталог Кёхеля, K. 550', url: 'https://kv.mozarteum.at/en/work/symphony-in-g-minor-11586' }, habsburgSource],
    recording: commons('9/99/Wolfgang_Amadeus_Mozart_-_Symphony_40_g-moll_-_1._Molto_allegro.ogg',
      'I. Molto allegro', 'Fulda Symphonic Orchestra / Simon Schindler / Franziska Früh', {
        title: 'EFF Open Audio License 1.0',
        url: 'https://web.archive.org/web/20070208085151/http://www.eff.org/IP/Open_licenses/20010421_eff_oal_1.0.html',
      }),
  },
  {
    id: 'magic-flute', composer: mozart, title: 'Волшебная флейта', year: 1791, country: habsburg,
    summary: 'Опера K. 620 написана на немецкое либретто Эмануэля Шиканедера. Премьера состоялась 30 сентября 1791 года в венском театре Ауф дер Виден.',
    sources: [
      { title: 'English National Opera · Волшебная флейта', url: 'https://www.eno.org/discover-opera/articles/mozarts-most-famous-music-where-to-start/' },
      { title: 'Austria.info · Моцарт', url: 'https://www.austria.info/en-gb/profiles/wolfgang-amadeus-mozart/' }, habsburgSource,
    ],
    recording: commons('0/08/Mozart_-_Magic_Flute_Overture.ogg', 'Увертюра', 'Czech National Symphony Orchestra / Musopen', license('CC0 1.0', 'publicdomain/zero/1.0')),
  },
  {
    id: 'swan-lake', composer: tchaikovsky, title: 'Лебединое озеро', year: 1876, period: '1875–1876', country: russianEmpire,
    summary: 'Чайковский начал работу над первым балетом летом 1875 года в Каменке и закончил партитуру весной 1876 года в Глебове под Москвой.',
    sources: [{ title: 'Boston Symphony Orchestra · Лебединое озеро', url: 'https://www.bso.org/works/tchaikovsky-swan-lake' }],
    recording: {
      youtube: 'cSGLGnHJDSQ', title: 'Акт II · фрагмент', credit: 'The Royal Ballet',
      source: { title: 'Официальный канал Royal Ballet and Opera', url: 'https://www.youtube.com/watch?v=cSGLGnHJDSQ' },
    },
  },
  {
    id: 'overture1812', composer: tchaikovsky, title: 'Торжественная увертюра «1812 год»', year: 1880, country: russianEmpire,
    summary: 'Увертюру op. 49 Чайковский написал в 1880 году по просьбе Николая Рубинштейна. Музыка отсылает к событиям Отечественной войны 1812 года.',
    sources: [{ title: 'Энциклопедия П. И. Чайковского · «1812 год»', url: 'https://tchaikovsky.sias.ru/articles/musical-compositions/symphonic-compositions/overtures-fantasies-and-other-compositions-for-orchestra/1812-god/' }],
    recording: commons('1/1f/1812_Overture.ogg', 'Увертюра', 'The United States Army Band / Thomas Rotondi, Jr.',
      license('Public Domain Mark 1.0', 'publicdomain/mark/1.0')),
  },
  {
    id: 'nutcracker', composer: tchaikovsky, title: 'Щелкунчик', year: 1892, period: '1891–1892', country: russianEmpire,
    summary: 'Чайковский писал и оркестровал двухактный балет op. 71 с февраля 1891 года по апрель 1892 года. В оригинальной партитуре после увертюры следуют пятнадцать номеров.',
    sources: [{ title: 'Tchaikovsky Research · Щелкунчик', url: 'https://en.tchaikovsky-research.net/pages/The_Nutcracker' }],
    recording: commons('9/9d/Tchaikovsky_-_Dance_of_the_Sugar_Plum_Fairy_-_The_Nutcracker.ogg',
      'Танец феи Драже', 'Free Classical Music', license('CC BY 3.0', 'licenses/by/3.0')),
  },
]

const publicDomain = license('Public Domain Mark 1.0', 'publicdomain/mark/1.0')
const eroicaPrefix = 'Beethoven_SymphonyNo.3Eroica_LudwigVanBeethoven-SymphonyNo.3InEFlatMajorEroicaOp.55-'
const fifthPrefix = 'Ludwig_van_Beethoven_-_symphony_no._5_in_c_minor,_op._67_-_'
const otherParts: Record<string, ClassicalPart[]> = {
  moonlight: [
    commons('f/f5/Moonlight_Sonata_Allegretto.ogg', 'II. Allegretto', 'Paul Pitman / Musopen', publicDomain),
    commons('1/1d/Moonlight_Sonata_Presto.ogg', 'III. Presto agitato', 'Paul Pitman / Musopen', publicDomain),
  ],
  eroica: [
    commons(`1/14/${eroicaPrefix}02-MarciaFunebreAdagioAssai.ogg`, 'II. Marcia funebre', 'Czech National Symphony Orchestra / Musopen', publicDomain),
    commons(`0/07/${eroicaPrefix}03-ScherzoAllegroVivace.ogg`, 'III. Scherzo', 'Czech National Symphony Orchestra / Musopen', publicDomain),
    commons(`6/6e/${eroicaPrefix}04-FinaleAllegroMolto.ogg`, 'IV. Finale', 'Czech National Symphony Orchestra / Musopen', publicDomain),
  ],
  fifth: [
    commons(`c/c0/${fifthPrefix}ii._andante_con_moto.ogg`, 'II. Andante con moto', 'Musopen', publicDomain),
    commons(`5/5b/${fifthPrefix}iii._allegro.ogg`, 'III. Allegro', 'Musopen', publicDomain),
    commons(`4/47/${fifthPrefix}iv._allegro.ogg`, 'IV. Allegro', 'Musopen', publicDomain),
  ],
}

export function classicalParts(work: ClassicalWork) {
  return work.recording ? [work.recording, ...(otherParts[work.id] ?? [])] : []
}
