import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import PairCard, { pairOf, pairTotal } from './PairCard'
import type { ChatProduct } from '../services/chat'

const piece = (id: number, price: number, extra: Partial<ChatProduct> = {}): ChatProduct => ({
  id, name: `Piece ${id}`, price, image: '', ...extra,
})

describe('pairOf', () => {
  it('takes the first two distinct pieces that can be bought', () => {
    const pair = pairOf([piece(1, 10, { ownership: 'owned' }), piece(2, 10, { inStock: false }), piece(3, 10), piece(3, 10), piece(4, 10)])
    expect(pair?.map(p => p.id)).toEqual([3, 4])
  })

  it('offers nothing for fewer than two buyable pieces', () => {
    expect(pairOf([piece(1, 10)])).toBeNull()
    expect(pairOf([piece(1, 10), piece(2, 10, { quantity: 0 })])).toBeNull()
  })
})

describe('pairTotal', () => {
  it('sums in integer cents, so cents never drift', () => {
    expect(pairTotal([piece(1, 0.1), piece(2, 0.2)])).toBe('$0.30')
    expect(pairTotal([piece(1, 58), piece(2, 34)])).toBe('$92')
    expect(pairTotal([piece(1, 19.99), piece(2, 34.01)])).toBe('$54')
  })
})

describe('PairCard', () => {
  const pair: [ChatProduct, ChatProduct] = [piece(1, 58), piece(2, 34)]

  it('adds both exactly once, then says so and stays disabled', () => {
    const onAddBoth = vi.fn()
    render(<PairCard pair={pair} inBag={new Set()} onAddBoth={onAddBoth} />)
    expect(screen.getByTestId('pair-total')).toHaveTextContent('$92 together')
    expect(document.body.textContent).not.toMatch(/budget/i)
    const button = screen.getByTestId('pair-add')
    fireEvent.click(button)
    fireEvent.click(button)
    expect(onAddBoth).toHaveBeenCalledTimes(1)
    expect(onAddBoth).toHaveBeenCalledWith(pair)
    expect(button).toBeDisabled()
    expect(button).toHaveTextContent('In your bag')
  })

  it('is not offered when a piece is already in the bag', () => {
    render(<PairCard pair={pair} inBag={new Set([2])} onAddBoth={vi.fn()} />)
    expect(screen.queryByTestId('pair-card')).toBeNull()
  })
})
