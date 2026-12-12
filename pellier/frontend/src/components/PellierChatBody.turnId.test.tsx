/**
 * The turn id in the storefront chat body.
 *
 * In the Builder view each settled turn names its id: the key its
 * tool_audit rows and CloudWatch spans are filed under. Shoppers never see
 * it, and a turn still revealing does not show it, so it never moves the
 * answer above it.
 */
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import PellierChatBody from './PellierChatBody'
import type { AgentChatMessage } from '../hooks/useAgentChat'

const TURN = 'turn-6f424b82ec064c07aa0f00d7e121be12'

function answer(over: Partial<AgentChatMessage> = {}): AgentChatMessage {
  return {
    role: 'assistant',
    content: 'The linen throw is in stock.',
    timestamp: new Date('2026-10-09T17:00:00Z'),
    agentStatus: 'complete',
    turnId: TURN,
    ...over,
  }
}

function renderBody(messages: AgentChatMessage[], builderView: boolean) {
  return render(
    <PellierChatBody
      messages={messages}
      sendMessage={vi.fn()}
      retryMessage={vi.fn()}
      onEditRequest={vi.fn()}
      onAuthenticate={vi.fn()}
      addToCart={vi.fn()}
      builderView={builderView}
    />,
  )
}

function stubClipboard(writeText: (text: string) => Promise<void>) {
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
}

afterEach(() => {
  Reflect.deleteProperty(navigator, 'clipboard')
  window.getSelection()?.removeAllRanges()
})

describe('the turn id in the Builder view', () => {
  it('names each settled turn by the id the backend sent', () => {
    renderBody([answer(), answer({ turnId: 'turn-2' })], true)
    const lines = screen.getAllByTestId('turn-id').map(line => line.textContent)
    expect(lines).toEqual([`Turn${TURN}`, 'Turnturn-2'])
  })

  it('is hidden from shoppers when the Builder view is off', () => {
    renderBody([answer()], false)
    expect(screen.queryByTestId('turn-id')).not.toBeInTheDocument()
  })

  it('waits for a streaming turn to settle, and shows nothing without an id', () => {
    renderBody([answer({ agentStatus: 'streaming' }), answer({ turnId: undefined })], true)
    expect(screen.queryByTestId('turn-id')).not.toBeInTheDocument()
  })

  it('names a failed turn too, since its spans are filed under the same id', () => {
    const failure = { code: 'service_unavailable' as const, retryable: true, query: 'a linen throw' }
    renderBody([answer({ content: '', failure })], true)
    expect(screen.getByTestId('turn-id')).toHaveTextContent(TURN)
  })

  it('sits inside the open fold when the turn has steps, and the Router finding stays on the closed fold', () => {
    const route = {
      id: 'route', label: 'Understanding your request', status: 'done' as const,
      finding: 'Sent to the Catalog agent (default)', tags: ['Router'],
    }
    renderBody([answer({ steps: [route] })], true)
    expect(screen.queryByTestId('turn-id')).not.toBeInTheDocument()
    expect(screen.getByTestId('turn-fold-route')).toHaveTextContent('Sent to the Catalog agent (default)')
    fireEvent.click(screen.getByTestId('turn-fold'))
    expect(screen.getByTestId('turn-id')).toHaveTextContent(TURN)
    expect(screen.queryByTestId('turn-fold-route')).not.toBeInTheDocument()
  })

  it('copies the id and says so', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    stubClipboard(writeText)
    renderBody([answer()], true)
    fireEvent.click(screen.getByRole('button', { name: 'Copy turn id' }))
    expect(writeText).toHaveBeenCalledWith(TURN)
    expect(await screen.findByRole('status')).toHaveTextContent('Turn id copied')
    expect(screen.getByRole('button', { name: 'Copy turn id' })).toBeInTheDocument()
  })

  it('selects the id when the clipboard refuses, so the shortcut still copies it', async () => {
    stubClipboard(vi.fn().mockRejectedValue(new Error('NotAllowedError')))
    renderBody([answer()], true)
    fireEvent.click(screen.getByRole('button', { name: 'Copy turn id' }))
    await waitFor(() => expect(window.getSelection()?.toString()).toBe(TURN))
    expect(screen.getByRole('button', { name: 'Copy turn id' })).toBeInTheDocument()
  })
})

describe('relative time of a terminal turn', () => {
  afterEach(() => vi.useRealTimers())

  it('keeps counting while nothing else re-renders the panel', () => {
    vi.useFakeTimers({ now: new Date('2026-10-09T17:02:00Z') })
    const sent = answer({ role: 'user', content: 'chair', source: 'terminal', turnId: undefined,
      timestamp: new Date('2026-10-09T17:00:00Z') })
    renderBody([sent], false)
    expect(screen.getByText(/Sent from the terminal, 2m ago/)).toBeInTheDocument()
    act(() => { vi.advanceTimersByTime(38 * 60_000) })
    expect(screen.getByText(/Sent from the terminal, 40m ago/)).toBeInTheDocument()
  })

  it('runs one interval however many terminal turns are shown', () => {
    vi.useFakeTimers({ now: new Date('2026-10-09T17:02:00Z') })
    const spy = vi.spyOn(window, 'setInterval')
    const turn = (n: number) => answer({ role: 'user', content: `q${n}`, source: 'terminal',
      turnId: `turn-${n}`, timestamp: new Date('2026-10-09T17:00:00Z') })
    renderBody([turn(1), turn(2), turn(3)], false)
    expect(spy.mock.calls.filter(([, ms]) => ms === 30_000)).toHaveLength(1)
    spy.mockRestore()
  })
})
