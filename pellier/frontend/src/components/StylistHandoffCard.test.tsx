import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'

import StylistHandoffCard from './StylistHandoffCard'

const HANDOFF = {
  channel: 'operator',
  status: 'open',
  customer_id: 'CUST-JESSICA',
  reason: 'Store credit for two returned items.',
  contact: { label: 'Talk to a person', mailto: 'help@pellier.example', response_window: 'Within 1 business day' },
  next_steps: ['A person at Pellier receives your note with the full context.'],
}

describe('the handoff card', () => {
  it('names a person, never a stylist, for a store credit request', () => {
    const { container } = render(<StylistHandoffCard handoff={HANDOFF} requestOpened />)
    expect(screen.getByRole('group', { name: 'Handed to a person' })).toBeInTheDocument()
    expect(container).not.toHaveTextContent(/stylist/i)
  })

  it('offers no second way to write in once the request is with the Operator', () => {
    render(<StylistHandoffCard handoff={HANDOFF} requestOpened />)
    expect(screen.queryByRole('link', { name: 'Talk to a person' })).toBeNull()
  })

  it('keeps the way to reach someone when nothing was opened', () => {
    render(<StylistHandoffCard handoff={HANDOFF} />)
    const link = screen.getByRole('link', { name: 'Talk to a person' })
    expect(decodeURIComponent(link.getAttribute('href') ?? '')).not.toMatch(/stylist|concierge/i)
  })
})
