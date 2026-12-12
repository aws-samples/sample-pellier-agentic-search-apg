import type React from 'react'

/** Escape closes an open disclosure and puts focus back on its summary, as a dialog's Escape would. */
export function closeOnEscape(event: React.KeyboardEvent<HTMLDetailsElement>): void {
  const details = event.currentTarget
  if (event.key !== 'Escape' || !details.open) return
  event.stopPropagation()
  details.open = false
  details.querySelector('summary')?.focus()
}
