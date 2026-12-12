/**
 * Whether the window is phone-narrow. The review page shows a compact item
 * breakdown on a phone and the full list beside the decision on a desk, so the
 * markup differs and a CSS-only switch would put every name in the page twice.
 */
import { useEffect, useState } from 'react'

export const NARROW_DESK_QUERY = '(max-width: 760px)'

export function useNarrowDesk(): boolean {
  const [narrow, setNarrow] = useState(() => window.matchMedia?.(NARROW_DESK_QUERY).matches ?? false)
  useEffect(() => {
    const query = window.matchMedia?.(NARROW_DESK_QUERY)
    if (!query) return undefined
    const update = () => setNarrow(query.matches)
    update()
    query.addEventListener?.('change', update)
    return () => query.removeEventListener?.('change', update)
  }, [])
  return narrow
}
