import { describe, expect, it } from 'vitest'
import { stockLine } from './stockLine'

describe('stockLine', () => {
  it('has nothing to point out when every warehouse holds the piece', () => {
    expect(stockLine({
      quantity: 20,
      warehouses: [
        { city: 'Brooklyn, NY', quantity: 4 },
        { city: 'Austin, TX', quantity: 6 },
      ],
    })).toEqual({ tone: 'good', label: null, available: true })
  })

  it('names the cities that hold it when some do not', () => {
    expect(stockLine({
      quantity: 20,
      warehouses: [
        { city: 'Brooklyn, NY', quantity: 0 },
        { city: 'Austin, TX', quantity: 6 },
        { city: 'Portland, OR', quantity: 14 },
      ],
    })).toEqual({ tone: 'pending', label: 'Ships from Austin and Portland', available: true })
    expect(stockLine({
      warehouses: [
        { city: 'Brooklyn, NY', quantity: 0 },
        { city: 'Austin, TX', quantity: 6 },
      ],
    })).toEqual({ tone: 'pending', label: 'Ships from Austin', available: true })
  })

  it('is red "Sold out" when no warehouse holds it', () => {
    expect(stockLine({
      quantity: 0,
      warehouses: [
        { city: 'Brooklyn, NY', quantity: 0 },
        { city: 'Austin, TX', quantity: 0 },
      ],
    })).toEqual({ tone: 'blocked', label: 'Sold out', available: false })
  })

  it('falls back to the catalog quantity without warehouse rows', () => {
    expect(stockLine({ quantity: 3, warehouses: [] })).toEqual({ tone: 'good', label: null, available: true })
    expect(stockLine({ quantity: 0 })).toEqual({ tone: 'blocked', label: 'Sold out', available: false })
  })

  it('is grey when stock was not read, never zero', () => {
    expect(stockLine({})).toEqual({ tone: 'pending', label: 'Not verified', available: false })
    expect(stockLine({ quantity: null, warehouses: null })).toEqual({ tone: 'pending', label: 'Not verified', available: false })
  })
})
