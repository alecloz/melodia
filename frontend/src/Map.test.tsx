import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import { Map } from './Map'
import { classics } from './classicalCatalog'

afterEach(cleanup)

it('previews intermediate years and commits one change when the pointer is released', () => {
  const onChoose = vi.fn()
  render(<Map era={{ country_key: 'RU', year: 1988 }} onChoose={onChoose} onRandom={vi.fn()}
    randomBusy={false} randomError="" onClassics={vi.fn()} />)
  const slider = screen.getByRole('slider', { name: 'Год эпохи' })
  fireEvent.pointerDown(slider)
  fireEvent.change(slider, { target: { value: '1989' } })
  fireEvent.change(slider, { target: { value: '1991' } })
  expect(screen.getByRole('heading', { name: 'СССР → Россия • 1991' })).toBeVisible()
  expect(screen.getByText('СССР до распада')).toBeVisible()
  expect(onChoose).not.toHaveBeenCalled()
  fireEvent.pointerUp(slider)
  expect(onChoose).toHaveBeenCalledExactlyOnceWith({ country_key: 'RU', year: 1991 })
})

it('lists nine distinct completion years across three composers, outside the main timeline', () => {
  expect(classics).toHaveLength(9)
  expect(new Set(classics.map(work => work.year)).size).toBe(9)
  for (const composer of new Set(classics.map(work => work.composer))) {
    expect(classics.filter(work => work.composer === composer)).toHaveLength(3)
  }
  expect(classics.every(work => work.year < 1960 && work.sources.length)).toBe(true)
})
