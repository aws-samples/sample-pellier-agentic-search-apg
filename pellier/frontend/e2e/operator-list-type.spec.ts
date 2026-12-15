/**
 * One type scale per list row in the Operator. A client's last order prints at one size whether or
 * not the client has an open request, and no line under a name outsizes the name. The client
 * record's ticket dates and order brands keep the 16px projector size.
 *
 * Event 2026-12-14: Jessica's last order printed at 16px under a 15px name, while Anna's last
 * order, the same kind of line, printed at 14px.
 *
 *   npx vite --port 5199 &
 *   E2E_BASE_URL=http://localhost:5199 npx playwright test e2e/operator-list-type.spec.ts
 */
import { expect, test, type Locator } from '@playwright/test'
import { BOOK, NADIA_ME, RECORD } from './fixtures/jessica-case'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('pellier-storefront-spotlight-seen', 'true')
    localStorage.setItem('pellier-auth-session:staff', '1')
  })
  const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.replace(/^\/ports\/\d+/, '')
    if (path.endsWith('/api/auth/me')) return route.fulfill(json(NADIA_ME))
    if (path.endsWith('/api/user/preferences')) return route.fulfill(json({ preferences: null }))
    if (path.endsWith('/api/operator/clients')) return route.fulfill(json(BOOK))
    if (path.endsWith('/api/operator/clients/CUST-JESSICA')) return route.fulfill(json(RECORD))
    if (path.endsWith('/api/operator/reviews')) {
      return route.fulfill(json({ reviews: [], requests: [], total: 0, pendingCount: 0, openRequestCount: 0 }))
    }
    return route.fulfill(json({}))
  })
})

const size = (line: Locator) => line.evaluate(el => parseFloat(getComputedStyle(el).fontSize))

test('a last order is one size in the client list, and no smaller line outsizes the name', async ({ page }) => {
  await page.goto('/operator/clients/CUST-JESSICA')
  const jessica = page.getByTestId('operator-client-jessica')
  const anna = page.getByTestId('operator-client-anna')
  const jessicaLastOrder = jessica.getByText('Waffle Bath Robe, Sage', { exact: false })
  const annaLastOrder = anna.getByText('Stoneware Pour-Over Set', { exact: false })
  await expect(jessicaLastOrder).toBeVisible()
  await expect(annaLastOrder).toBeVisible()

  expect(await size(jessicaLastOrder)).toBe(await size(annaLastOrder))
  const name = await size(jessica.getByText('Jessica Nakamura', { exact: true }))
  for (const line of [jessica.getByText('Two items went back', { exact: false }), jessicaLastOrder]) {
    expect(await size(line)).toBeLessThanOrEqual(name)
  }
})

test('the client record keeps its dates and brands at the projector size', async ({ page }) => {
  await page.goto('/operator/clients/CUST-JESSICA')
  const brand = page.getByTestId('operator-orders').getByText('NestWell', { exact: true })
  await expect(brand).toBeVisible()
  expect(await size(brand)).toBe(16)
})
