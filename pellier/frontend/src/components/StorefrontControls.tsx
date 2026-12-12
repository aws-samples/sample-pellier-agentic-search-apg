/**
 * The storefront's two account controls, mounted at the right end of the shared
 * bar on Storefront routes only: the bag and the shopper chip.
 *
 * The chip names only the shopper session that answered `/api/auth/me`, never
 * the edit on screen and never the staff session the same browser may hold on
 * the Operator. Signed out it reads "Choose a shopper". Either way it opens the
 * shared PersonaModal, where choosing a shopper is a real sign-in with their
 * demo account. It stays on screen while Ask Pellier is docked; the panel's own
 * "Signed in as" row is a second route to the same chooser. On a phone the chip
 * keeps only its avatar or icon, and the accessible name carries the words.
 *
 * Between 781px and 899px both live in the Storefront row instead (see
 * `useControlsInRow`).
 *
 * The bag is the same control the Storefront row used to hold: the count from
 * CartContext (`bag-count`) and the same action, opening the bag. It renders
 * nothing where no bag exists.
 */
import { useEffect, useState } from 'react'
import { ChevronDown, ShoppingBag, User as UserIcon } from 'lucide-react'
import { useOptionalCart } from '../contexts/CartContext'
import { usePersona } from '../contexts/PersonaContext'
import { SHOPPER } from '../copy'
import { getPersonaPhoto } from '../data/personaPhotos'
import { Avatar, IconButton } from '../design/primitives'
import { shopperName, useSignedInShopper } from '../hooks/useShopperSignIn'
import PersonaModal from './PersonaModal'
import '../styles/storefront-controls.css'

/**
 * The widths where the shared bar has no room for the bag and the chip beside
 * its other switches (above a phone, below a small laptop). There the
 * Storefront row, which is empty on its right, holds them instead, so one bag
 * and one chip are on screen at every width.
 */
const ROW_MEDIA = '(min-width: 781px) and (max-width: 899px)'

export function useControlsInRow(): boolean {
  const [inRow, setInRow] = useState(() => window.matchMedia?.(ROW_MEDIA).matches ?? false)
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const query = window.matchMedia(ROW_MEDIA)
    const sync = () => setInRow(query.matches)
    sync()
    query.addEventListener('change', sync)
    return () => query.removeEventListener('change', sync)
  }, [])
  return inRow
}

export function BagButton() {
  const cart = useOptionalCart()
  if (!cart) return null
  const count = cart.items.reduce((sum, item) => sum + item.quantity, 0)
  return (
    <div className="pellier-bag">
      <IconButton
        icon={<ShoppingBag className="h-5 w-5" />}
        ariaLabel="Bag"
        onClick={() => cart.setCartOpen(true)}
        size="md"
      />
      {count > 0 ? (
        <span data-testid="bag-count" className="pellier-bag-count">
          {count}
        </span>
      ) : null}
    </div>
  )
}

export function ShopperChip() {
  const shopper = useSignedInShopper()
  const { persona } = usePersona()
  const [open, setOpen] = useState(false)
  // The edit describes the session only when it is the same shopper's.
  const edit = shopper && persona?.id === shopper ? persona : null
  const name = shopper ? (edit?.display_name ?? shopperName(shopper)) : null
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        data-testid="persona-pill"
        data-signed-in={shopper ? 'true' : 'false'}
        className={`pellier-account-pill pellier-shopper-chip${shopper ? ' pellier-account-pill-active' : ''}`}
        aria-label={name ? SHOPPER.signedInAs(name) : SHOPPER.CHOOSE}
        aria-haspopup="dialog"
        aria-expanded={open}
      >
        {shopper ? (
          <Avatar
            initial={edit?.avatar_initial ?? name ?? ''}
            bgColor={edit?.avatar_color}
            photoUrl={getPersonaPhoto(shopper)}
            size="sm"
          />
        ) : (
          <UserIcon className="h-4 w-4" aria-hidden />
        )}
        <span className="pellier-shopper-chip-name">{name ?? SHOPPER.CHOOSE}</span>
        <ChevronDown size={14} className="pellier-shopper-chip-chev" aria-hidden />
      </button>
      <PersonaModal open={open} onClose={() => setOpen(false)} />
    </>
  )
}
