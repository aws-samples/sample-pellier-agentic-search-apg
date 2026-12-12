/**
 * useAskBar: the state behind the search-or-ask bar.
 *
 * The bar is one field for a search, a question or a request. Submitting it
 * opens the docked Ask Pellier panel with the text, which is the only way a
 * turn starts from the page. Folded onto a results page (`compact`), the field
 * keeps the question the page shows (`query`), whether it was asked here or in
 * the panel. Beneath it the suggestions are the store's moments while signed
 * out, and only the signed-in shopper's own prompts, read from Aurora
 * (`/api/scenarios`), once a shopper is chosen.
 */
import { useCallback, useEffect, useState } from 'react'
import { usePersona } from '../contexts/PersonaContext'
import { useStoreResults } from '../contexts/StoreResultsContext'
import { useUI } from '../contexts/UIContext'
import { apiFetch } from '../services/apiBase'

export interface LiveScenario {
  id: number
  ordinal: number
  prompt: string
  journeyRole?: 'required' | 'explore'
}

export interface AskBar {
  value: string
  setValue: (value: string) => void
  submit: (question: string) => void
  /** The shopper's own prompts; empty while signed out or still loading. */
  suggestions: LiveScenario[]
  /** The signed-in shopper's first name, or null while signed out. */
  shopperName: string | null
  /** The dock carries the same starting ideas, so the page shows them once. */
  dockOpen: boolean
  compact: boolean
}

export function useAskBar(compact = false, query?: string): AskBar {
  const { openDrawerWithQuery, activeModal } = useUI()
  const { persona } = usePersona()
  const [value, setValue] = useState('')
  const [suggestions, setSuggestions] = useState<LiveScenario[]>([])

  const storeVisits = useStoreResults()?.storeVisits ?? 0
  useEffect(() => {
    setValue(compact && query ? query : '')
  }, [compact, query, storeVisits])

  useEffect(() => {
    if (!persona) {
      setSuggestions([])
      return
    }
    let active = true
    const controller = new AbortController()
    setSuggestions([])
    void apiFetch(`/api/scenarios?persona=${encodeURIComponent(persona.id)}`, {
      signal: controller.signal,
    })
      .then(async response => {
        if (!response.ok) throw new Error(`Live scenario request failed: ${response.status}`)
        return response.json() as Promise<{ scenarios?: LiveScenario[] }>
      })
      .then(payload => {
        if (!active) return
        setSuggestions(
          (payload.scenarios ?? [])
            .filter(scenario =>
              scenario.journeyRole ? scenario.journeyRole === 'required' : scenario.ordinal <= 3,
            )
            .slice(0, 3),
        )
      })
      .catch(() => {
        if (active) setSuggestions([])
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [persona])

  const submit = useCallback(
    (question: string) => {
      const trimmed = question.trim()
      if (!trimmed) return
      openDrawerWithQuery(trimmed)
      setValue(compact ? trimmed : '')
    },
    [compact, openDrawerWithQuery],
  )

  return {
    value,
    setValue,
    submit,
    suggestions,
    shopperName: persona ? persona.display_name : null,
    dockOpen: activeModal === 'drawer',
    compact,
  }
}
