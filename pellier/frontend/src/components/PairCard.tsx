/**
 * PairCard: the two pieces an answer names together, with their combined price
 * and one "Add both" action. It reads only the products the answer named, in
 * stock and not already owned. The total is summed in integer cents, never
 * compared to a budget: a price limit applies to each piece, not to the pair.
 * Once added it says so and stays, disabled, so a second press cannot add again.
 */
import { useState } from 'react'
import { Check } from 'lucide-react'
import type { ChatProduct } from '../services/chat'
import { PAIR } from '../copy'
import { imageSrc } from '../utils/assetPath'
import { formatPrice } from '../utils/money'
import '../styles/pellier-chat.css'

export function inStock(product: ChatProduct): boolean {
  return product.inStock !== false && product.quantity !== 0
}

/** The first two distinct pieces the answer names that can be bought. */
export function pairOf(products: ChatProduct[]): [ChatProduct, ChatProduct] | null {
  const seen = new Set<number>()
  const eligible: ChatProduct[] = []
  for (const product of products) {
    if (product.ownership === 'owned' || !inStock(product) || seen.has(product.id)) continue
    if (!Number.isFinite(product.price)) continue
    seen.add(product.id)
    eligible.push(product)
  }
  return eligible.length >= 2 ? [eligible[0], eligible[1]] : null
}

/** The pair's combined price, summed in integer cents. */
export function pairTotal(pair: [ChatProduct, ChatProduct]): string {
  const cents = pair.reduce((sum, product) => sum + Math.round(product.price * 100), 0)
  return formatPrice(cents / 100)
}

interface PairCardProps {
  pair: [ChatProduct, ChatProduct]
  /** Ids already in the bag: a pair with a piece in the bag is not offered. */
  inBag: ReadonlySet<number>
  onAddBoth: (pair: [ChatProduct, ChatProduct]) => void
}

export default function PairCard({ pair, inBag, onAddBoth }: PairCardProps) {
  const [added, setAdded] = useState(false)
  const [first, second] = pair
  if (!added && (inBag.has(first.id) || inBag.has(second.id))) return null
  const press = () => {
    if (added) return
    setAdded(true)
    onAddBoth(pair)
  }
  return (
    <section className="ec-pair" data-testid="pair-card" aria-label={PAIR.LABEL}>
      <span className="ec-pair-photos" aria-hidden="true">
        {pair.map(product => (
          <span key={product.id} className="ec-pair-photo">
            {product.image ? <img src={imageSrc(product.image)} alt="" loading="lazy" /> : null}
          </span>
        ))}
      </span>
      <span className="ec-pair-body">
        <span className="ec-pair-total" data-testid="pair-total">{PAIR.together(pairTotal(pair))}</span>
        <span className="ec-pair-names">{first.name}, {second.name}</span>
      </span>
      <button
        type="button"
        className="ec-pair-add"
        data-testid="pair-add"
        data-added={added ? 'true' : undefined}
        aria-label={added ? undefined : PAIR.addBothFor(first.name, second.name)}
        disabled={added}
        onClick={press}
      >
        {added ? <Check size={14} aria-hidden="true" /> : null}
        {added ? PAIR.ADDED : PAIR.ADD_BOTH}
      </button>
    </section>
  )
}
