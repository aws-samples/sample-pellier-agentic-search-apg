import { readFileSync } from 'node:fs'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { UIProvider } from '../contexts/UIContext'
import SurfaceNavigation from './SurfaceNavigation'
import { BUILDER_VIEW_KEY, SkillModeToggle, useBuilderView } from './turn'

const cart = vi.hoisted(() => ({ items: [] as Array<{ productId: number; quantity: number }>, setCartOpen: vi.fn() }))
const auth = vi.hoisted(() => ({ username: '', persona: null as null | { id: string; display_name: string; avatar_initial: string; avatar_color: string } }))
vi.mock('../contexts/CartContext', () => ({ useOptionalCart: () => cart }))
vi.mock('../contexts/PersonaContext', () => ({ usePersona: () => ({ persona: auth.persona }) }))
vi.mock('../contexts/AuthContext', () => ({
  useOptionalAuth: () => (auth.username
    ? { isAuthenticated: true, user: { username: auth.username }, refresh: vi.fn() }
    : null),
}))
vi.mock('./PersonaModal', () => ({
  default: ({ open }: { open: boolean }) => (open ? <div role="dialog" aria-label="Choose a shopper dialog" /> : null),
}))

afterEach(() => {
  cart.items = []
  auth.username = ''
  auth.persona = null
  cart.setCartOpen.mockClear()
})

function Probe() {
  const location = useLocation()
  const navigate = useNavigate()
  return <>
    <output data-testid="location">{location.pathname}{location.search}{location.hash}</output>
    <button onClick={() => navigate(-1)}>Browser back</button>
  </>
}

describe('connected surface navigation', () => {
  it('returns to the exact review after visiting the storefront', () => {
    render(<UIProvider><MemoryRouter initialEntries={['/operator/reviews/42#operator-review-decision']}>
      <SurfaceNavigation /><Probe />
    </MemoryRouter></UIProvider>)
    fireEvent.click(screen.getByRole('link', { name: 'Storefront' }))
    fireEvent.click(screen.getByRole('link', { name: 'Operator' }))
    expect(screen.getByTestId('location')).toHaveTextContent('/operator/reviews/42#operator-review-decision')
    expect(screen.getByRole('link', { name: 'Operator' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getAllByRole('link', { current: 'page' })).toHaveLength(1)
  })

  it.each([
    ['returns to an Operator page', '/signin?returnTo=%2Foperator%2Freviews'],
    ['was opened for the Operator by name', '/signin?workspace=operator'],
  ])('marks the Operator as current on a sign-in page that %s', (_case, address) => {
    render(<UIProvider><MemoryRouter initialEntries={[address]}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    expect(screen.getByRole('link', { name: 'Operator' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getAllByRole('link', { current: 'page' })).toHaveLength(1)
  })

  it.each([
    ['names no return', '/signin'],
    ['returns to the collection', '/signin?returnTo=%2Fproduct%2F17'],
    ['names a return on another site', '/signin?returnTo=https%3A%2F%2Fexample.com%2Foperator%2F'],
  ])('keeps the Storefront current on a sign-in page that %s', (_case, address) => {
    render(<UIProvider><MemoryRouter initialEntries={[address]}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    expect(screen.getByRole('link', { name: 'Storefront' })).toHaveAttribute('aria-current', 'page')
    expect(screen.getAllByRole('link', { current: 'page' })).toHaveLength(1)
  })

  it('keeps a product location when browser history returns from another surface', () => {
    render(<UIProvider><MemoryRouter initialEntries={['/product/17']}>
      <SurfaceNavigation /><Probe />
    </MemoryRouter></UIProvider>)
    fireEvent.click(screen.getByRole('link', { name: 'Operator' }))
    fireEvent.click(screen.getByRole('button', { name: 'Browser back' }))
    expect(screen.getByRole('link', { name: 'Storefront' })).toHaveAttribute('href', '/product/17')
    expect(screen.getByRole('link', { name: 'Storefront' })).toHaveAttribute('aria-current', 'page')
  })
})

describe('the global Builder view switch', () => {
  function Reader() {
    const [on] = useBuilderView()
    return <output data-testid="builder-reader">{on ? 'on' : 'off'}</output>
  }

  it('lives in the header, starts on, and moves every reader together', () => {
    localStorage.removeItem(BUILDER_VIEW_KEY)
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation /><Reader /><SkillModeToggle />
    </MemoryRouter></UIProvider>)
    const toggle = screen.getByRole('switch', { name: 'Builder view' })
    expect(toggle).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('builder-reader')).toHaveTextContent('on')
    // The skills switch belongs to the dock and shows only with Builder view on.
    expect(screen.getByRole('switch', { name: 'Agent loads its skills' })).toBeInTheDocument()

    act(() => toggle.click())
    expect(screen.getByRole('switch', { name: 'Builder view' })).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByTestId('builder-reader')).toHaveTextContent('off')
    expect(localStorage.getItem(BUILDER_VIEW_KEY)).toBe('off')
    expect(screen.queryByRole('switch', { name: 'Agent loads its skills' })).toBeNull()
    act(() => screen.getByRole('switch', { name: 'Builder view' }).click())
    expect(localStorage.getItem(BUILDER_VIEW_KEY)).toBe('on')
  })

  it('shows on the Operator too, and not on sign-in', () => {
    const operator = render(<UIProvider><MemoryRouter initialEntries={['/operator']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    expect(screen.getByRole('switch', { name: 'Builder view' })).toBeInTheDocument()
    operator.unmount()
    render(<UIProvider><MemoryRouter initialEntries={['/signin']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    expect(screen.queryByRole('switch', { name: 'Builder view' })).toBeNull()
  })
})

describe('the header landmark and accessible names', () => {
  it('holds every switch inside a labelled region, with the Builder switch named', () => {
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    const region = screen.getByRole('region', { name: 'Pellier controls' })
    expect(region).toContainElement(screen.getByRole('switch', { name: 'Builder view' }))
    expect(region).toContainElement(screen.getByTestId('theme-control'))
    expect(region).toContainElement(screen.getByRole('link', { name: 'Operator' }))
    expect(region).toContainElement(screen.getByTestId('header-ask-pellier'))
    expect(screen.queryByTestId('surface-menu-button')).toBeNull()
  })
})

describe('the header on a phone', () => {
  function phone(matches: boolean) {
    vi.spyOn(window, 'matchMedia').mockImplementation(query => ({
      matches: matches && query.includes('max-width: 780px'),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    }))
  }
  afterEach(() => vi.restoreAllMocks())

  it('folds the surface switch, Builder view and theme into a menu beside Ask Pellier', () => {
    phone(true)
    localStorage.removeItem(BUILDER_VIEW_KEY)
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    const button = screen.getByRole('button', { name: 'Open menu' })
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByTestId('header-ask-pellier')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Operator' })).toBeNull()
    expect(screen.queryByRole('switch', { name: 'Builder view' })).toBeNull()
    expect(screen.queryByTestId('theme-control')).toBeNull()

    fireEvent.click(button)
    expect(screen.getByRole('button', { name: 'Close menu' })).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByRole('link', { name: 'Operator' })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: 'Builder view' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('theme-control')).toBeInTheDocument()

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.getByRole('button', { name: 'Open menu' })).toHaveFocus()
    expect(screen.queryByRole('link', { name: 'Operator' })).toBeNull()
  })

  it('holds the storefront links on the Storefront, so a phone has one menu', () => {
    phone(true)
    render(<UIProvider><MemoryRouter initialEntries={['/about']}>
      <SurfaceNavigation /><Probe />
    </MemoryRouter></UIProvider>)
    expect(screen.queryByRole('navigation', { name: 'Storefront' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    const links = within(screen.getByRole('navigation', { name: 'Storefront' })).getAllByRole('link')
    expect(links.map(link => link.textContent)).toEqual(['Shop', 'Stories', 'About'])
    expect(links[2]).toHaveAttribute('aria-current', 'page')
    fireEvent.click(links[0])
    expect(screen.getByTestId('location').textContent).toBe('/#shop')
    expect(screen.queryByRole('navigation', { name: 'Storefront' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
  })

  it('closes the menu when Shop scrolls the same page to the collection', () => {
    phone(true)
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation /><Probe />
    </MemoryRouter></UIProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    fireEvent.click(within(screen.getByRole('navigation', { name: 'Storefront' })).getByRole('link', { name: 'Shop' }))
    expect(screen.getByTestId('location').textContent).toBe('/#shop')
    expect(screen.queryByRole('navigation', { name: 'Storefront' })).toBeNull()
  })

  it('leaves the storefront links out on the Operator and on a wider screen', () => {
    phone(true)
    const { unmount } = render(<UIProvider><MemoryRouter initialEntries={['/operator/reviews']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    expect(screen.queryByRole('navigation', { name: 'Storefront' })).toBeNull()
    unmount()

    phone(false)
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation />
    </MemoryRouter></UIProvider>)
    expect(screen.queryByRole('navigation', { name: 'Storefront' })).toBeNull()
  })

  it('closes the menu once a surface is chosen', () => {
    phone(true)
    render(<UIProvider><MemoryRouter initialEntries={['/']}>
      <SurfaceNavigation /><Probe />
    </MemoryRouter></UIProvider>)
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    fireEvent.click(screen.getByRole('link', { name: 'Operator' }))
    expect(screen.getByTestId('location')).toHaveTextContent('/operator/reviews')
    expect(screen.getByRole('button', { name: 'Open menu' })).toBeInTheDocument()
  })
})

describe('the bag and the shopper chip', () => {
  const at = (address: string) => render(<UIProvider><MemoryRouter initialEntries={[address]}>
    <SurfaceNavigation />
  </MemoryRouter></UIProvider>)

  it.each(['/', '/product/17', '/about', '/storyboard'])('sit on the Storefront route %s', (address) => {
    at(address)
    expect(screen.getByRole('button', { name: 'Bag' })).toBeInTheDocument()
    expect(screen.getByTestId('persona-pill')).toBeInTheDocument()
  })

  it.each(['/operator', '/operator/reviews/42', '/signin', '/signin?workspace=operator'])(
    'are absent on %s',
    (address) => {
      at(address)
      expect(screen.queryByRole('button', { name: 'Bag' })).toBeNull()
      expect(screen.queryByTestId('persona-pill')).toBeNull()
    },
  )

  it('puts the bag left of Ask Pellier and the chip right of it', () => {
    at('/')
    const bag = screen.getByRole('button', { name: 'Bag' })
    const ask = screen.getByTestId('header-ask-pellier')
    const chip = screen.getByTestId('persona-pill')
    expect(bag.compareDocumentPosition(ask) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    expect(ask.compareDocumentPosition(chip) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows the live bag count, and opens the bag', () => {
    cart.items = [{ productId: 1, quantity: 2 }, { productId: 2, quantity: 1 }]
    at('/')
    expect(screen.getAllByTestId('bag-count')).toHaveLength(1)
    expect(screen.getByTestId('bag-count')).toHaveTextContent('3')
    fireEvent.click(screen.getByRole('button', { name: 'Bag' }))
    expect(cart.setCartOpen).toHaveBeenCalledWith(true)
  })

  it('updates the count when the bag changes', () => {
    const view = at('/')
    expect(screen.queryByTestId('bag-count')).toBeNull()
    cart.items = [{ productId: 1, quantity: 1 }]
    view.rerender(<UIProvider><MemoryRouter initialEntries={['/']}><SurfaceNavigation /></MemoryRouter></UIProvider>)
    expect(screen.getByTestId('bag-count')).toHaveTextContent('1')
  })

  it('invites a signed-out visitor to choose a shopper, and opens the chooser', () => {
    at('/')
    const chip = screen.getByTestId('persona-pill')
    expect(chip).toHaveAccessibleName('Choose a shopper')
    expect(chip).toHaveTextContent('Choose a shopper')
    fireEvent.click(chip)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('names the signed-in shopper session, and says so in its accessible name', () => {
    auth.username = 'anna'
    auth.persona = { id: 'anna', display_name: 'Anna Lindqvist', avatar_initial: 'A', avatar_color: '#5a3528' }
    at('/')
    const chip = screen.getByTestId('persona-pill')
    expect(chip).toHaveAccessibleName('Signed in as Anna Lindqvist')
    expect(chip).toHaveTextContent('Anna Lindqvist')
    fireEvent.click(chip)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('names the session, not an edit left from another shopper', () => {
    auth.username = 'theo'
    auth.persona = { id: 'anna', display_name: 'Anna Lindqvist', avatar_initial: 'A', avatar_color: '#5a3528' }
    at('/')
    expect(screen.getByTestId('persona-pill')).toHaveAccessibleName('Signed in as Theo')
  })

  it('never names a staff session', () => {
    auth.username = 'nadia'
    at('/')
    expect(screen.getByTestId('persona-pill')).toHaveAccessibleName('Choose a shopper')
  })
})

describe('the phone breakpoint', () => {
  // The bar's own switches need about 780px in one row: at 600px they ran 107px past the
  // edge and at 768px 2px past it, so the bar folds to its menu at 780px and below.
  it('folds the bar before its switches overflow, in the script and the stylesheet alike', () => {
    const script = readFileSync('src/components/SurfaceNavigation.tsx', 'utf8')
    const css = readFileSync('src/styles/surface-navigation.css', 'utf8')
    const header = readFileSync('src/components/Header.tsx', 'utf8')
    expect(script).toContain("const PHONE_MEDIA = '(max-width: 780px)'")
    expect(css).toContain('@media (max-width: 780px) {\n  .pellier-surface-bar { gap: 8px; }')
    expect(css).toContain('@media (min-width: 781px) {')
    expect(header).toContain("window.matchMedia('(max-width: 780px)')")
  })
})
