/**
 * One line under the price: whether the piece can go out, and how soon.
 *
 * It names the warehouse with the shortest ship window that holds the piece, from
 * the rows the availability panel lists. Nothing is said when stock was not read,
 * because that must never look like sold out.
 */
import { PRODUCT_DETAIL } from '../copy'
import type { ProductAvailability } from '../services/types'

export function dispatchLine(availability: ProductAvailability | null): string | null {
  const rows = availability?.warehouses ?? []
  if (rows.length === 0) return null
  const holding = rows.filter(row => row.quantity > 0)
  if (holding.length === 0) return PRODUCT_DETAIL.SOLD_OUT
  const soonest = holding.reduce((best, row) =>
    (row.shipWindowMin ?? Infinity) < (best.shipWindowMin ?? Infinity) ? row : best)
  const { shipWindowMin: min, shipWindowMax: max } = soonest
  if (typeof min !== 'number' || typeof max !== 'number') return PRODUCT_DETAIL.IN_STOCK
  return PRODUCT_DETAIL.dispatch(soonest.city.split(',')[0].trim(), min, max)
}
