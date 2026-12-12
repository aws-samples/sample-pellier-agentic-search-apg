/**
 * EditorialFeature: the storefront's first screen, one photograph and one line.
 *
 * Three store-wide slides, paged by hand with Previous and Next. Nothing
 * advances on its own, so there is no timer to pause. The call to action
 * puts the slide's request into the docked Ask Pellier panel; it is an
 * explicit click, never a turn started on load. The headline is the page's
 * h1. The text sits on a fade from the page ground, so it reads in both
 * themes whatever the photograph holds.
 */
import { useId, useState } from 'react'
import { ArrowLeft, ArrowRight } from 'lucide-react'
import { useUI } from '../contexts/UIContext'
import { EDITORIAL_FEATURE } from '../copy'
import { splitHeadlineAtAccent } from '../utils/headlineAccent'
import ResponsiveImage from './ResponsiveImage'

const SLIDES = EDITORIAL_FEATURE.slides

function pad(value: number): string {
  return String(value).padStart(2, '0')
}

export default function EditorialFeature() {
  const { openDrawerWithQuery } = useUI()
  const [index, setIndex] = useState(0)
  const textId = useId()
  const slide = SLIDES[index]
  const headline = splitHeadlineAtAccent(slide.HEADLINE, slide.ACCENT)
  const step = (by: number) => setIndex(current => (current + by + SLIDES.length) % SLIDES.length)

  return (
    <section
      data-testid="pellier-hero"
      data-compact="false"
      aria-roledescription="carousel"
      aria-label={EDITORIAL_FEATURE.LABEL}
      className="pellier-feature"
    >
      <div className="pellier-feature-photo" aria-hidden="true">
        <ResponsiveImage
          key={slide.IMAGE}
          src={slide.IMAGE}
          widths={[960, 1600]}
          sizes="100vw"
          alt=""
          className="pellier-feature-img"
          fetchPriority={index === 0 ? 'high' : undefined}
        />
      </div>
      <div
        className="pellier-feature-inner"
        role="group"
        aria-roledescription="slide"
        aria-label={`${index + 1} of ${SLIDES.length}`}
      >
        {/* The region stays mounted so each new slide is announced; the copy
            inside remounts per slide to replay its entrance. */}
        <div id={textId} aria-live="polite">
          <div className="pellier-feature-copy" key={index}>
            <p className="pellier-feature-eyebrow" data-testid="pellier-hero-eyebrow">{slide.EYEBROW}</p>
            <h1 data-testid="pellier-hero-headline" className="pellier-statement pellier-feature-headline">
              {headline.before}
              {headline.accent ? <em>{headline.accent}</em> : null}
              {headline.after}
            </h1>
            <p data-testid="pellier-hero-subheadline" className="pellier-feature-lede">{slide.LEDE}</p>
            <button
              type="button"
              className="pellier-action pellier-feature-cta"
              data-testid="pellier-feature-cta"
              onClick={() => openDrawerWithQuery(slide.PROMPT)}
            >
              {slide.CTA}
              <ArrowRight size={16} aria-hidden="true" />
            </button>
          </div>
        </div>
        <div className="pellier-feature-pager">
          <button
            type="button"
            className="pellier-feature-step"
            aria-label={EDITORIAL_FEATURE.PREVIOUS}
            aria-controls={textId}
            onClick={() => step(-1)}
          >
            <ArrowLeft size={16} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="pellier-feature-step"
            aria-label={EDITORIAL_FEATURE.NEXT}
            aria-controls={textId}
            onClick={() => step(1)}
          >
            <ArrowRight size={16} aria-hidden="true" />
          </button>
          <span className="pellier-feature-count" aria-hidden="true">
            <span>{pad(index + 1)}</span>
            <span className="pellier-feature-track">
              <span style={{ width: `${((index + 1) / SLIDES.length) * 100}%` }} />
            </span>
            <span>{pad(SLIDES.length)}</span>
          </span>
        </div>
      </div>
    </section>
  )
}
