import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import PellierHero from './PellierHero'
import { EDITORIAL_FEATURE, PAGE_TITLE } from '../copy'

let activeModal: string | null = null
const openDrawerWithQuery = vi.fn()

vi.mock('../contexts/PersonaContext', () => ({
  usePersona: () => ({ persona: null, switching: false, switchError: null }),
}))

vi.mock('../contexts/UIContext', () => ({
  useUI: () => ({ openDrawerWithQuery, openModal: vi.fn(), activeModal }),
}))


const SLIDES = EDITORIAL_FEATURE.slides

describe('PellierHero', () => {
  beforeEach(() => {
    activeModal = null
    openDrawerWithQuery.mockReset()
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('{}', { status: 200 }))))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('leads with the first feature: eyebrow, headline, lede and one call to action', () => {
    render(<PellierHero />)
    const first = SLIDES[0]
    expect(screen.getByTestId('pellier-hero-eyebrow')).toHaveTextContent(first.EYEBROW)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(first.HEADLINE)
    expect(screen.getByTestId('pellier-hero-subheadline')).toHaveTextContent(first.LEDE)
    expect(screen.getByRole('button', { name: first.CTA })).toBeInTheDocument()
    expect(screen.getByTestId('pellier-hero')).toHaveAttribute('data-compact', 'false')
  })

  it('names no shopper and chooses none here', () => {
    render(<PellierHero />)
    expect(screen.queryByRole('button', { name: /^(Anna|Marco|Theo|Jessica)$/ })).not.toBeInTheDocument()
    expect(vi.mocked(fetch)).not.toHaveBeenCalled()
  })

  it('pages by hand: Next and Previous wrap, and nothing advances by itself', () => {
    vi.useFakeTimers()
    render(<PellierHero />)
    vi.advanceTimersByTime(60_000)
    expect(screen.getByTestId('pellier-hero-headline')).toHaveTextContent(SLIDES[0].HEADLINE)

    fireEvent.click(screen.getByRole('button', { name: EDITORIAL_FEATURE.NEXT }))
    expect(screen.getByTestId('pellier-hero-headline')).toHaveTextContent(SLIDES[1].HEADLINE)
    expect(screen.getByRole('group', { name: `2 of ${SLIDES.length}` })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: EDITORIAL_FEATURE.PREVIOUS }))
    fireEvent.click(screen.getByRole('button', { name: EDITORIAL_FEATURE.PREVIOUS }))
    expect(screen.getByTestId('pellier-hero-headline')).toHaveTextContent(SLIDES[SLIDES.length - 1].HEADLINE)
    vi.useRealTimers()
  })

  it('announces a new slide from one live region that stays mounted', () => {
    render(<PellierHero />)
    const region = screen.getByTestId('pellier-hero-headline').closest('[aria-live="polite"]')
    expect(region).not.toBeNull()
    fireEvent.click(screen.getByRole('button', { name: EDITORIAL_FEATURE.NEXT }))
    expect(region).toBeInTheDocument()
    expect(region).toHaveTextContent(SLIDES[1].HEADLINE)
  })

  it('asks nothing on load, and sends the slide request to the dock only when clicked', () => {
    render(<PellierHero />)
    expect(openDrawerWithQuery).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: SLIDES[0].CTA }))
    expect(openDrawerWithQuery).toHaveBeenCalledTimes(1)
    expect(openDrawerWithQuery).toHaveBeenCalledWith(SLIDES[0].PROMPT)
  })

  it('folds to the bar while results show, with the question the page shows', () => {
    render(<PellierHero compact query="A linen shirt" />)
    expect(screen.getByTestId('pellier-hero')).toHaveAttribute('data-compact', 'true')
    expect(screen.getByTestId('pellier-hero-search')).toHaveValue('A linen shirt')
    expect(screen.queryByTestId('pellier-hero-headline')).not.toBeInTheDocument()
  })

  it('keeps one page heading for assistive tech while results show', () => {
    render(<PellierHero compact query="A linen shirt" />)
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(PAGE_TITLE)
  })
})
