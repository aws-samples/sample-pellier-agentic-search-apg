import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const addToCart = vi.fn()
let bag: { items: Array<{ productId: number }>; addToCart: typeof addToCart } | undefined
vi.mock('../contexts/CartContext', () => ({ useOptionalCart: () => bag }))

import ProductCard from './ProductCard'
import type { PellierProduct } from '../services/types'

const PRODUCT: PellierProduct = {
  id: 905,
  brand: 'Pellier',
  name: 'Waffle Bath Robe',
  color: 'Sage',
  price: 64,
  rating: 4.4,
  reviewCount: 12,
  category: 'Bath and body',
  imageUrl: '/products/missing-photo-for-this-piece.webp',
  tags: ['bath'],
  quantity: 3,
}

function renderCard(product: PellierProduct = PRODUCT) {
  return render(<MemoryRouter><ProductCard product={product} index={0} /></MemoryRouter>)
}

describe('ProductCard', () => {
  it('keeps a product without photography readable and linked, without requesting an image', () => {
    const { container } = renderCard({ ...PRODUCT, imageUrl: '' })
    expect(container.querySelector('img')).toBeNull()
    expect(screen.getByText('Photo not available')).toBeInTheDocument()
    expect(screen.getByTestId('product-card-link-905')).toHaveAttribute('href', '/product/905')
    expect(screen.getByText('$64')).toBeInTheDocument()
  })
  it('leaves the frame empty when the photo fails, instead of a broken image and its alt text', () => {
    const { container } = renderCard()
    const img = container.querySelector('img')
    expect(img).not.toBeNull()
    fireEvent.error(img as HTMLImageElement)
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('.pellier-card-photo')).not.toBeNull()
    expect(screen.getByTestId('product-card-link-905')).toHaveTextContent('Waffle Bath Robe')
  })

  it('formats the price through the shared formatter', () => {
    renderCard({ ...PRODUCT, price: 1284 })
    expect(screen.getByText('$1,284')).toBeInTheDocument()
  })

  it('shows the colour only when another card in the grid shares the name', () => {
    const { container, rerender } = renderCard({ ...PRODUCT, name: 'Linen Overshirt', color: 'Olive' })
    expect(container.querySelector('.pellier-card-color')).toBeNull()
    rerender(<MemoryRouter><ProductCard product={{ ...PRODUCT, name: 'Linen Overshirt', color: 'Olive' }} index={0} showColor /></MemoryRouter>)
    expect(container.querySelector('.pellier-card-color')).toHaveTextContent('Olive')
  })

  describe('quick add', () => {
    beforeEach(() => {
      addToCart.mockReset()
      bag = { items: [], addToCart }
    })

    it('adds the piece once, as a quick add, and then says it is in the bag', () => {
      const view = renderCard()
      fireEvent.click(screen.getByRole('button', { name: 'Add Waffle Bath Robe to your bag' }))
      expect(addToCart).toHaveBeenCalledTimes(1)
      expect(addToCart).toHaveBeenCalledWith({
        productId: 905, name: 'Waffle Bath Robe', price: 64, image: PRODUCT.imageUrl, origin: 'search-quick-add',
      })
      bag = { items: [{ productId: 905 }], addToCart }
      view.rerender(<MemoryRouter><ProductCard product={PRODUCT} index={0} /></MemoryRouter>)
      expect(screen.getByRole('button', { name: 'Waffle Bath Robe is in your bag' })).toHaveAttribute('data-added', 'true')
    })

    it('shows a piece already in the bag as added', () => {
      bag = { items: [{ productId: 905 }], addToCart }
      renderCard()
      expect(screen.getByRole('button', { name: 'Waffle Bath Robe is in your bag' })).toBeInTheDocument()
    })

    it('offers none for a piece that is sold out or not verified', () => {
      const { unmount } = renderCard({ ...PRODUCT, quantity: 0 })
      expect(screen.queryByTestId('product-card-add-905')).toBeNull()
      unmount()
      renderCard({ ...PRODUCT, quantity: undefined })
      expect(screen.queryByTestId('product-card-add-905')).toBeNull()
    })

    it('offers none where there is no bag', () => {
      bag = undefined
      renderCard()
      expect(screen.queryByTestId('product-card-add-905')).toBeNull()
    })
  })
})
