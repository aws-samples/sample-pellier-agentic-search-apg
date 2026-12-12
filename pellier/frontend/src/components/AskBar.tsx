/**
 * AskBar: the storefront's search-or-ask field and its suggestions.
 *
 * `AskForm` is the field: a search and a question are the same thing, and
 * Enter opens the docked Ask Pellier panel with the text. `AskSuggestions` is
 * one row beneath it: the store's moments while signed out, the signed-in
 * shopper's own prompts once one is chosen, and nothing while the panel is
 * open, because the panel carries the same starting ideas. Both read one
 * `useAskBar` result, so the page holds a single bar.
 */
import type { FormEvent } from 'react'
import { ArrowUp } from 'lucide-react'
import { ASK_BAR } from '../copy'
import type { AskBar } from '../hooks/useAskBar'

export function AskForm({ bar, className }: { bar: AskBar; className?: string }) {
  const onSubmit = (event: FormEvent) => {
    event.preventDefault()
    bar.submit(bar.value)
  }
  return (
    <form role="search" onSubmit={onSubmit} className={['pellier-askbar', className ?? ''].filter(Boolean).join(' ')}>
      <div className="pellier-askfield">
        <input
          type="text"
          data-testid="pellier-hero-search"
          value={bar.value}
          onChange={event => bar.setValue(event.target.value)}
          placeholder={ASK_BAR.PLACEHOLDER}
          aria-label={ASK_BAR.LABEL}
          autoComplete="off"
        />
        <button type="submit" className="pellier-send" aria-label={ASK_BAR.SEND}>
          <ArrowUp size={16} strokeWidth={2.2} aria-hidden="true" />
        </button>
      </div>
    </form>
  )
}

export function AskSuggestions({ bar }: { bar: AskBar }) {
  if (bar.compact || bar.dockOpen) return null
  if (bar.shopperName) {
    if (bar.suggestions.length === 0) return null
    return (
      <div
        className="pellier-chips"
        data-testid="pellier-hero-pills"
        role="group"
        aria-label={ASK_BAR.promptsFor(bar.shopperName)}
      >
        <span className="pellier-chip-label" aria-hidden="true">{ASK_BAR.TRY}</span>
        {bar.suggestions.map(scenario => (
          <button
            key={scenario.id}
            type="button"
            onClick={() => bar.submit(scenario.prompt)}
            className="pellier-prompt-pill"
          >
            {scenario.prompt}
          </button>
        ))}
      </div>
    )
  }
  return (
    <div className="pellier-chips" data-testid="pellier-hero-moments" role="group" aria-label="Moments">
      <span className="pellier-chip-label" aria-hidden="true">{ASK_BAR.TRY}</span>
      {ASK_BAR.MOMENTS.map(moment => (
        <button key={moment} type="button" className="pellier-chip" onClick={() => bar.submit(moment)}>
          {moment}
        </button>
      ))}
    </div>
  )
}
