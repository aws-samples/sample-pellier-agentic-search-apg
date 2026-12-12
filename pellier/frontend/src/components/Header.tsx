/**
 * Header — the storefront's local row beneath the shared SurfaceNavigation.
 *
 * Shop, Stories and About stay local; the shared bar owns the wordmark, the
 * surface switch, the theme control, the Ask Pellier button, the bag and the
 * shopper chip.
 *
 * The bag and the shopper chip sit at the right end of the shared bar on
 * Storefront routes (StorefrontControls), so this row holds the destinations
 * and, on a narrow screen, the navigation menu.
 *
 * Copy comes from `copy.ts`. Every color is a token. The row's ground,
 * hairline and stacking are `.pellier-storefront-header` in
 * surface-navigation.css, so the sticky row never depends on a utility.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useUI } from '../contexts/UIContext'
import { NAV } from '../copy'
import AnnouncementBar from './AnnouncementBar'
import { BagButton, ShopperChip, useControlsInRow } from './StorefrontControls'
import {
  Menu,
  X,
} from 'lucide-react'

// Keep old NavItem values for backward compatibility with consuming pages,
// plus new values for the redesigned nav.
export type NavItem =
  | 'home'
  | 'shop'
  | 'storyboard'
  | 'stories'
  | 'discover'
  | 'about'
  | 'account'
  | 'ask-pellier'

interface HeaderProps {
  /** Which nav item is the current page. Defaults to 'home'. */
  current?: NavItem
  /** Optional click handler fired when any nav link is activated. */
  onNavigate?: (item: NavItem) => void
}

/** Storefront destinations. Ask Pellier lives in the shared bar above. */
const NAV_ITEMS: Array<{ item: NavItem; label: string }> = [
  { item: 'shop', label: NAV.SHOP },
  { item: 'stories', label: NAV.STORIES },
  { item: 'about', label: NAV.ABOUT },
]

const MENU_EASE: [number, number, number, number] = [0.16, 1, 0.3, 1]

// ---------------------------------------------------------------------------
// NavLink
// ---------------------------------------------------------------------------

interface NavLinkProps {
  item: NavItem
  label: string
  current: NavItem
  onClick?: (item: NavItem) => void
}

function NavLink({ item, label, current, onClick }: NavLinkProps) {
  const isCurrent = current === item || (current === 'home' && item === 'shop')
  const to = item === 'stories' ? '/storyboard' : item === 'about' ? '/about' : '/#shop'
  return (
    <Link
      data-nav-item={item}
      data-current={isCurrent ? 'true' : 'false'}
      aria-current={isCurrent ? 'page' : undefined}
      className="pellier-nav-link"
      to={to}
      onClick={(event) => {
        // Preserve open-in-new-tab and the browser's link menu.
        if (onClick && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey && event.button === 0) {
          event.preventDefault()
          onClick(item)
        }
      }}
    >
      {label}
    </Link>
  )
}

// ---------------------------------------------------------------------------
// Header
// ---------------------------------------------------------------------------

export default function Header(props: HeaderProps) {
  return (
    <>
      <AnnouncementBar />
      <StorefrontNavigation {...props} />
    </>
  )
}

function StorefrontNavigation({
  current = 'home',
  onNavigate,
}: HeaderProps) {
  const { openModal } = useUI()
  const headerRef = useRef<HTMLElement>(null)
  const menuToggleRef = useRef<HTMLButtonElement>(null)
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false)
  const reduceMotion = Boolean(useReducedMotion())
  const controlsInRow = useControlsInRow()
  const navItems = NAV_ITEMS

  const handleNavigate = useCallback(
    (item: NavItem) => {
      setMobileMenuOpen(false)
      if (item === 'ask-pellier') {
        openModal('drawer')
        return
      }
      onNavigate?.(item)
    },
    [onNavigate, openModal],
  )

  useEffect(() => {
    if (!mobileMenuOpen) return
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setMobileMenuOpen(false)
        menuToggleRef.current?.focus()
      }
    }
    const handleOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !headerRef.current?.contains(event.target)) setMobileMenuOpen(false)
    }
    const handleFocusOut = (event: FocusEvent) => {
      if (event.target instanceof Node && !headerRef.current?.contains(event.target)) setMobileMenuOpen(false)
    }
    // On a desktop the links are inline; on a phone they move to the shared bar's menu.
    const desktop = window.matchMedia('(min-width: 1024px)')
    const phone = window.matchMedia('(max-width: 780px)')
    const closeOnDesktop = () => { if (desktop.matches || phone.matches) setMobileMenuOpen(false) }
    window.addEventListener('keydown', handleKeyDown)
    document.addEventListener('pointerdown', handleOutside)
    document.addEventListener('focusin', handleFocusOut)
    desktop.addEventListener('change', closeOnDesktop)
    phone.addEventListener('change', closeOnDesktop)
    return () => {
      window.removeEventListener('keydown', handleKeyDown)
      document.removeEventListener('pointerdown', handleOutside)
      document.removeEventListener('focusin', handleFocusOut)
      desktop.removeEventListener('change', closeOnDesktop)
      phone.removeEventListener('change', closeOnDesktop)
    }
  }, [mobileMenuOpen])


  return (
    <header
      ref={headerRef}
      role="banner"
      data-testid="sticky-header"
      className="pellier-storefront-header"
    >
      <nav
        aria-label="Primary"
        className="relative h-[var(--pellier-storefront-nav-height,56px)] px-[var(--pellier-gutter)]"
      >
        <div className="mx-auto flex h-full items-center justify-between gap-4">
          {/* Left: the storefront's destinations */}
          <div className="hidden min-w-0 items-center gap-5 lg:flex">
            {navItems.map(({ item, label }) => (
              <NavLink
                key={item}
                item={item}
                label={label}
                current={current}
                onClick={handleNavigate}
              />
            ))}
          </div>

          <Link to="/#shop" className="pellier-nav-link whitespace-nowrap lg:hidden">The collection</Link>

          {/* Right: the bag and the chip where the shared bar has no room for them, then the menu on a narrow screen */}
          <div className="flex items-center gap-1.5 justify-end min-w-0">
            {controlsInRow ? <><ShopperChip /><BagButton /></> : null}
            <button
              ref={menuToggleRef}
              type="button"
              aria-label={mobileMenuOpen ? 'Close navigation' : 'Open navigation'}
              aria-expanded={mobileMenuOpen}
              aria-controls="pellier-mobile-navigation"
              onClick={() => setMobileMenuOpen(open => !open)}
              className="pellier-header-menu-toggle inline-flex h-[44px] w-[44px] shrink-0 items-center justify-center rounded-full text-ink hover:bg-recessed focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-copper lg:hidden"
            >
              {mobileMenuOpen ? <X className="h-5 w-5" aria-hidden /> : <Menu className="h-5 w-5" aria-hidden />}
            </button>
          </div>
        </div>

        <AnimatePresence initial={false}>
          {mobileMenuOpen ? (
            // The page under the open menu is dimmed the way the chooser and
            // the bag dim theirs.
            <motion.div
              key="mobile-navigation-scrim"
              aria-hidden="true"
              data-testid="mobile-menu-scrim"
              className="absolute left-0 right-0 top-full h-[100dvh] bg-ink/20 lg:hidden"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: reduceMotion ? 0.12 : 0.18, ease: MENU_EASE }}
              onClick={() => setMobileMenuOpen(false)}
            />
          ) : null}
          {mobileMenuOpen ? (
            <motion.div
              key="mobile-navigation"
              id="pellier-mobile-navigation"
              data-testid="mobile-menu"
              className="absolute left-0 right-0 top-full border-b border-line bg-page px-4 py-3 shadow-lift lg:hidden"
              initial={
                reduceMotion
                  ? { opacity: 0 }
                  : { opacity: 0, transform: 'translateY(-6px)' }
              }
              animate={
                reduceMotion
                  ? { opacity: 1 }
                  : { opacity: 1, transform: 'translateY(0)' }
              }
              exit={
                reduceMotion
                  ? { opacity: 0 }
                  : { opacity: 0, transform: 'translateY(-6px)' }
              }
              transition={{
                duration: reduceMotion ? 0.12 : 0.18,
                ease: MENU_EASE,
              }}
              style={{ transformOrigin: 'top center' }}
            >
              <div className="grid gap-1">
                {navItems.map(({ item, label }) => (
                  <NavLink
                    key={item}
                    item={item}
                    label={label}
                    current={current}
                    onClick={handleNavigate}
                  />
                ))}
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>
      </nav>
    </header>
  )
}
