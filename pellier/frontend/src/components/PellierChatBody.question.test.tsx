/**
 * Each answer reads its own question.
 *
 * The follow-up chip under the latest answer comes from the question that
 * opened that answer's turn. These tests pin that pairing when the question is
 * several messages back and when the same question is asked twice in a row.
 */
import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'

import PellierChatBody from './PellierChatBody'
import type { AgentChatMessage } from '../hooks/useAgentChat'
import { WORKSHOP_JOURNEYS } from '../data/workshopJourneys'

const [ANNA_FIRST, ANNA_SECOND] = WORKSHOP_JOURNEYS.anna.prompts
const [THEO_FIRST, THEO_SECOND] = WORKSHOP_JOURNEYS.theo.prompts

let tick = 0

function question(content: string): AgentChatMessage {
  tick += 1
  return { role: 'user', content, timestamp: new Date(Date.UTC(2026, 11, 1, 9, 0, tick)) }
}

function answer(content = 'Here is what I found.'): AgentChatMessage {
  tick += 1
  return {
    role: 'assistant',
    content,
    timestamp: new Date(Date.UTC(2026, 11, 1, 9, 0, tick)),
    agentStatus: 'complete',
  }
}

function chips(messages: AgentChatMessage[]): string[] {
  const { container, unmount } = render(
    <MemoryRouter>
      <PellierChatBody
        messages={messages}
        sendMessage={vi.fn()}
        retryMessage={vi.fn()}
        onEditRequest={vi.fn()}
        onAuthenticate={vi.fn()}
        addToCart={vi.fn()}
        persona={null}
      />
    </MemoryRouter>,
  )
  const found = Array.from(container.querySelectorAll('.ec-followup')).map(
    (chip) => chip.textContent ?? '',
  )
  unmount()
  return found
}

describe('the question each answer reads', () => {
  it('uses the question directly before the latest answer', () => {
    const found = chips([question(THEO_FIRST), answer(), question(ANNA_FIRST), answer()])
    expect(found).toContain(ANNA_SECOND)
    expect(found).not.toContain(THEO_SECOND)
  })

  it('reaches a question several messages back', () => {
    const found = chips([
      question(THEO_FIRST),
      answer(),
      question(ANNA_FIRST),
      answer('First part.'),
      answer('Second part.'),
      answer('Third part.'),
    ])
    expect(found).toContain(ANNA_SECOND)
    expect(found).not.toContain(THEO_SECOND)
  })

  it('pairs an answer with the newer of two identical questions in a row', () => {
    const found = chips([
      question(THEO_FIRST),
      answer(),
      question(ANNA_FIRST),
      question(ANNA_FIRST),
      answer(),
    ])
    expect(found).toContain(ANNA_SECOND)
    expect(found).not.toContain(THEO_SECOND)
  })

  it('gives an answer with no question before it no journey chip', () => {
    const found = chips([answer()])
    expect(found).not.toContain(ANNA_SECOND)
    expect(found).not.toContain(THEO_SECOND)
  })

  it('does not carry an earlier question past a later one that ends its journey', () => {
    const found = chips([question(ANNA_FIRST), answer(), question(ANNA_SECOND), answer()])
    expect(found).not.toContain(ANNA_SECOND)
  })
})
