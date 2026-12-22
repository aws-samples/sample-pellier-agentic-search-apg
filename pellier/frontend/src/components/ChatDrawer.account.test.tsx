import { fireEvent, render, screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const state = vi.hoisted(() => ({
  openModal: vi.fn(),
  closeModal: vi.fn(),
  dismissDrawer: vi.fn(),
  consumePendingQuery: vi.fn(() => null),
  setInputValue: vi.fn(),
  clearChat: vi.fn(),
  sendMessage: vi.fn(),
  retryMessage: vi.fn(),
  addToCart: vi.fn(),
  signedInAs: null as string | null,
}))

vi.mock('../contexts/PersonaContext', () => ({
  usePersona: () => ({
    persona: { id: 'marco', display_name: 'Marco Delgado', avatar_initial: 'M', avatar_color: '#333' },
    switchPersona: vi.fn(),
    signOut: vi.fn(),
  }),
}))
vi.mock('../contexts/UIContext', async importOriginal => ({
  ...await importOriginal<typeof import('../contexts/UIContext')>(),
  useUI: () => ({
    activeModal: 'drawer',
    openModal: state.openModal,
    closeModal: state.closeModal,
    dismissDrawer: state.dismissDrawer,
    drawerOpenedByShopper: () => false,
    consumePendingQuery: state.consumePendingQuery,
    setTurnRunning: vi.fn(),
  }),
}))
vi.mock('../contexts/LayoutContext', () => ({
  useLayout: () => ({ guardrailsEnabled: true }),
}))
vi.mock('../contexts/CartContext', () => ({
  useCart: () => ({ addToCart: state.addToCart }),
}))
vi.mock('../hooks/useAgentChat', () => ({
  useAgentChat: () => ({
    messages: [],
    inputValue: '',
    isLoading: false,
    setInputValue: state.setInputValue,
    clearChat: state.clearChat,
    sendMessage: state.sendMessage,
    retryMessage: state.retryMessage,
  }),
}))
vi.mock('../hooks/useShopperSignIn', async importOriginal => ({
  ...await importOriginal<typeof import('../hooks/useShopperSignIn')>(),
  useSignedInShopper: () => state.signedInAs,
}))
vi.mock('./PellierChatBody', () => ({ default: () => null }))
vi.mock('./PellierWelcome', () => ({ default: () => null }))
vi.mock('./StatusLines', () => ({ default: () => <dl data-testid="status-lines" /> }))

import ChatDrawer from './ChatDrawer'

describe('identity in the Ask Pellier panel', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    state.signedInAs = null
  })

  it('chooses a shopper in the empty panel, and offers no other way in', () => {
    render(<ChatDrawer />)
    const group = screen.getByRole('group', { name: 'Signed in as' })
    expect(within(group).getAllByRole('button').map(chip => chip.textContent)).toEqual([
      'Anna', 'Marco', 'Theo', 'Jessica',
    ])
    expect(screen.getByTestId('persona-identity-boundary')).toBeInTheDocument()
    expect(screen.queryByTestId('workshop-sign-in')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sign in/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/scenario/i)).not.toBeInTheDocument()
  })

  it('asks for a customer while nobody is signed in, and points at the bar and the chips', () => {
    render(<ChatDrawer />)
    expect(screen.getByTestId('ask-panel-subtitle')).toHaveTextContent('Pick a customer to start')
    expect(screen.getByTestId('ask-panel-empty')).toHaveTextContent(
      'choose a shopper below to follow their story: finding, checking stock, remembering, then asking a person before money moves.',
    )
  })

  it('names the signed-in shopper on one button, which opens the shopper row and session facts', () => {
    state.signedInAs = 'marco'
    render(<ChatDrawer />)
    expect(screen.queryByTestId('ask-panel-subtitle')).toBeNull()
    const account = screen.getByRole('button', { name: 'Marco, shopper and session' })
    expect(account).toHaveAttribute('aria-expanded', 'false')
    const menu = screen.getByTestId('ask-account-menu')
    expect(menu).toHaveAttribute('hidden')

    fireEvent.click(account)
    expect(account).toHaveAttribute('aria-expanded', 'true')
    expect(menu).not.toHaveAttribute('hidden')
    expect(within(menu).getByRole('group', { name: 'Signed in as' })).toBeInTheDocument()
    expect(menu).toContainElement(screen.getByTestId('status-lines'))
  })

  it('closes the menu on Escape without closing the panel, and gives focus back', () => {
    state.signedInAs = 'marco'
    const page = vi.fn()
    window.addEventListener('keydown', page)
    try {
      render(<ChatDrawer />)
      const account = screen.getByTestId('ask-account')
      fireEvent.click(account)
      fireEvent.keyDown(screen.getByTestId('ask-switch-shopper'), { key: 'Escape' })
      expect(screen.getByTestId('ask-account-menu')).toHaveAttribute('hidden')
      expect(account).toHaveFocus()
      expect(page).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', page)
    }
  })

  it('puts the four shoppers in the empty state, not in a strip above the thread', () => {
    render(<ChatDrawer />)
    const body = screen.getByTestId('ask-panel-empty').closest('.cd-body') as HTMLElement
    expect(body).toContainElement(screen.getByTestId('ask-shoppers'))
    expect(body).toContainElement(screen.getByTestId('persona-identity-boundary'))
  })

  it('closes when the shopper asks, and remembers it', () => {
    render(<ChatDrawer />)
    fireEvent.click(screen.getByRole('button', { name: 'Close Ask Pellier' }))
    expect(state.dismissDrawer).toHaveBeenCalledTimes(1)
  })

  it('keeps the session facts one click away while signed out too', () => {
    render(<ChatDrawer />)
    expect(screen.getByTestId('ask-account-menu')).toHaveAttribute('hidden')
    fireEvent.click(screen.getByRole('button', { name: 'Session' }))
    expect(screen.getByTestId('ask-account-menu')).not.toHaveAttribute('hidden')
    expect(screen.getByText('Session details')).toBeInTheDocument()
    expect(screen.getByTestId('status-lines')).toBeInTheDocument()
  })
})
