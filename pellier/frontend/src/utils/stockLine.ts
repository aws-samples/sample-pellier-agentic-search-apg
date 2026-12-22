/**
 * A product card's stock line, for the cards that need one.
 *
 * In stock everywhere is the ordinary case and goes unsaid (`label` is null), so
 * a tag means something: red when nothing holds the piece, grey when stock was
 * not read, and grey naming the cities when only some warehouses hold it ("Ships
 * from Austin and Portland"), so a Brooklyn shopper learns it before asking.
 */
import type { TagTone } from '../components/turn/StatusTag'

export interface StockSource {
  /** `product_catalog.quantity`, the catalog's aggregate stock cache. */
  quantity?: number | null
  /** Per-warehouse rows, `city` as the warehouse names it ("Austin, TX"). */
  warehouses?: ReadonlyArray<{ city: string; quantity: number }> | null
}

export interface StockLine {
  tone: TagTone
  /** Null when there is nothing to point out. */
  label: string | null
  /** At least one unit can go out, so the card may offer to add it. */
  available: boolean
}

/** "Austin, TX" reads as "Austin" on a card. */
function cityName(city: string): string {
  return city.split(',')[0].trim()
}

function joinCities(cities: string[]): string {
  if (cities.length <= 1) return cities.join('')
  return `${cities.slice(0, -1).join(', ')} and ${cities[cities.length - 1]}`
}

export function stockLine(product: StockSource): StockLine {
  const warehouses = product.warehouses ?? []
  if (warehouses.length > 0) {
    const stocked = Array.from(
      new Set(warehouses.filter((row) => row.quantity > 0).map((row) => cityName(row.city))),
    )
    if (stocked.length === 0) return { tone: 'blocked', label: 'Sold out', available: false }
    if (stocked.length === warehouses.length) return { tone: 'good', label: null, available: true }
    return { tone: 'pending', label: `Ships from ${joinCities(stocked)}`, available: true }
  }
  if (typeof product.quantity === 'number') {
    return product.quantity > 0
      ? { tone: 'good', label: null, available: true }
      : { tone: 'blocked', label: 'Sold out', available: false }
  }
  return { tone: 'pending', label: 'Not verified', available: false }
}
