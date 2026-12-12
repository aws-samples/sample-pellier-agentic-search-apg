/**
 * The review page by keyboard: tab order follows the reading order, every
 * control shows a focus ring, focus lands on the next valid action (never on
 * the page body) after each decision, Escape closes a disclosure and returns to
 * its summary, and the one status region announces each changed outcome,
 * including a second denial.
 *
 *   npx vite --port 5199 &
 *   E2E_BASE_URL=http://localhost:5199 npx playwright test e2e/operator-review-accessibility.spec.ts
 */
import { expect, test, type Page } from '@playwright/test'
import {
  ANSWERED_REQUEST, APPROVED_REVIEW, BOOK, EXECUTED_REVIEW, NADIA_ME, PENDING_REVIEW, RECORD, RECORDED_ONCE, WRITE_KEY, detail,
} from './fixtures/jessica-case'

const NOTHING = {
  idempotencyKey: WRITE_KEY, creditRows: 0, creditIds: [], amountCents: null, auditRows: 0, auditIds: [],
  appliedAuditRows: 0, appliedAuditIds: [], auditCaller: null, readable: true,
}
const DENIED_NOTE = 'The Gateway answered: denied, 2026-10-04 15:03 UTC. AgentCore Policy denied it before the tool ran.'
const DENIED = {
  ...EXECUTED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'DENY', aurora: 'NOT_REACHED', evidence: 'NO_EXECUTION' },
  execution: {
    ...EXECUTED_REVIEW.execution, rail: null, notes: { policy: DENIED_NOTE },
    lastAttempt: { ...EXECUTED_REVIEW.execution.lastAttempt, outcome: 'denied', policy: 'DENY', label: 'The Gateway answered: denied', detail: 'Tool call not allowed' },
  },
}

interface Desk { review: Record<string, unknown>; record: Record<string, unknown> | null; executions: number; denials: number }

async function stub(page: Page, desk: Desk) {
  const json = (body: unknown) => ({ status: 200, contentType: 'application/json', body: JSON.stringify(body) })
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.replace(/^\/ports\/\d+/, '')
    if (path.endsWith('/api/auth/me')) return route.fulfill(json(NADIA_ME))
    if (path.endsWith('/api/user/preferences')) return route.fulfill(json({ preferences: null }))
    if (path.endsWith('/api/operator/clients')) return route.fulfill(json(BOOK))
    if (path.endsWith('/api/operator/clients/CUST-JESSICA')) return route.fulfill(json({ ...RECORD, reviews: [desk.review], requests: [ANSWERED_REQUEST] }))
    if (path.endsWith('/api/operator/reviews')) return route.fulfill(json({ reviews: [desk.review], requests: [], total: 1, pendingCount: 0, openRequestCount: 0 }))
    if (path.endsWith('/api/operator/reviews/41/confirm')) {
      desk.review = APPROVED_REVIEW
      return route.fulfill(json({ reviewId: 41, status: 'approved', humanState: 'confirmed', decidedBy: 'sub-nadia', decidedByName: 'nadia', decidedAt: '2026-10-04T15:02:00Z', assurance: APPROVED_REVIEW.assurance }))
    }
    if (path.endsWith('/api/operator/reviews/41/execute')) {
      desk.executions += 1
      const denied = desk.executions <= desk.denials
      desk.review = denied ? DENIED : EXECUTED_REVIEW
      desk.record = denied ? NOTHING : RECORDED_ONCE
      return route.fulfill(json({
        reviewId: 41, rail: 'gateway-mcp', executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, actorPrincipal: 'sub-nadia',
        assurance: desk.review.assurance, notes: { policy: DENIED_NOTE }, tool: 'give_store_credit',
        result: denied ? { status: 'denied' } : { status: 'success', credit_id: 12, idempotent_replay: desk.executions > desk.denials + 1 },
        record: desk.record,
      }))
    }
    if (path.endsWith('/api/operator/reviews/41')) return route.fulfill(json(detail(desk.review, desk.record)))
    return route.fulfill(json({}))
  })
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    sessionStorage.setItem('pellier-storefront-spotlight-seen', 'true')
    localStorage.setItem('pellier-auth-session:staff', '1')
    localStorage.setItem('pellier-builder-view', 'on')
  })
})

/** The call has ended and the reread has landed: the status settled and the focused action is usable. */
async function settled(page: Page) {
  await expect(page.getByTestId('operator-credit-live')).toHaveCount(0)
  await expect(page.locator('[data-testid="operator-proposed-credit"] button:disabled')).toHaveCount(0)
  await page.waitForTimeout(150)
}

const activeTestId = (page: Page) => page.evaluate(() => document.activeElement?.getAttribute('data-testid') ?? document.activeElement?.tagName ?? '')

test('focus lands on the next action after approve, a denial, a second denial and a replay', async ({ page }) => {
  const desk: Desk = { review: PENDING_REVIEW, record: null, executions: 0, denials: 2 }
  await stub(page, desk)
  await page.goto('/operator/reviews/41')
  const card = page.getByTestId('operator-proposed-credit')
  const status = card.getByRole('status')
  await expect(status).toHaveCount(1)

  await page.getByTestId('operator-review-confirm').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('operator-review-execute')).toBeVisible()
  await expect.poll(() => activeTestId(page)).toBe('operator-review-execute')
  await expect(status).toContainText('Approved')
  await settled(page)

  await page.keyboard.press('Enter')
  await expect(page.getByTestId('operator-credit-denied')).toBeVisible()
  await expect.poll(() => activeTestId(page)).toBe('operator-review-execute')
  const first = await page.getByTestId('operator-credit-denied').elementHandle()
  await settled(page)

  await page.keyboard.press('Enter')
  await expect.poll(async () => (await page.getByTestId('operator-credit-denied').elementHandle()) !== first).toBe(true)
  await expect(status).toHaveCount(1)
  await expect(status).toContainText('No credit was written')
  await expect.poll(() => activeTestId(page)).toBe('operator-review-execute')
  await settled(page)

  await page.keyboard.press('Enter')
  await expect(page.getByTestId('operator-credit-recorded')).toBeVisible()
  await expect(status).toContainText('Credit issued')
  await expect.poll(() => activeTestId(page)).toBe('operator-review-retry')
  await settled(page)

  await page.keyboard.press('Enter')
  await expect(page.getByTestId('operator-credit-replayed')).toBeVisible()
  await expect(status).toContainText('Paid once')
  await expect.poll(() => activeTestId(page)).toBe('operator-review-retry')
  expect(await activeTestId(page)).not.toBe('BODY')
})

test('focus lands on the card when Decline leaves no action', async ({ page }) => {
  const desk: Desk = { review: PENDING_REVIEW, record: null, executions: 0, denials: 0 }
  await stub(page, desk)
  await page.route('**/api/operator/reviews/41/decline', route => {
    desk.review = { ...PENDING_REVIEW, status: 'declined', humanState: 'declined', assurance: { ...PENDING_REVIEW.assurance, human: 'DECLINED' } }
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ reviewId: 41, status: 'declined', humanState: 'declined', decidedBy: 'sub-nadia', decidedByName: 'nadia', decidedAt: '2026-10-04T15:02:00Z', assurance: (desk.review as { assurance: unknown }).assurance }) })
  })
  await page.goto('/operator/reviews/41')
  await page.getByTestId('operator-review-decline').focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('operator-credit-title')).toHaveText('Declined')
  await expect.poll(() => activeTestId(page)).toBe('operator-proposed-credit')
})

test('tab order follows the reading order and every stop shows a focus ring', async ({ page }) => {
  const desk: Desk = { review: APPROVED_REVIEW, record: null, executions: 0, denials: 0 }
  await stub(page, desk)
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/operator/reviews/41')
  await expect(page.getByTestId('operator-review-execute')).toBeVisible()
  const order: string[] = []
  const unringed: string[] = []
  for (let step = 0; step < 40; step += 1) {
    await page.keyboard.press('Tab')
    const stop = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null
      if (!el || el === document.body) return null
      const style = getComputedStyle(el)
      const ring = style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0
      const shadow = style.boxShadow !== 'none'
      const label = el.getAttribute('data-testid') || el.getAttribute('aria-label') || (el.textContent || '').trim().slice(0, 30)
      const inside = (sel: string) => Boolean(el.closest(sel))
      const region = inside('.op-crumbs') ? 'crumbs' : inside('.op-case') ? 'case' : inside('.op-aside') ? 'decision' : inside('.op-rail') ? 'rail' : inside('.op-bar') ? 'bar' : 'other'
      return { label, ring: ring || shadow, region }
    })
    if (!stop) break
    order.push(`${stop.region}:${stop.label}`)
    if (!stop.ring) unringed.push(`${stop.region}:${stop.label}`)
  }
  expect(unringed, 'controls with no visible focus indicator').toEqual([])
  const regions = order.map(entry => entry.split(':')[0]).filter((region, i, all) => region !== all[i - 1])
  const body = regions.filter(region => ['crumbs', 'case', 'decision', 'rail'].includes(region))
  expect(body).toEqual(['crumbs', 'case', 'decision', 'rail'])
})

test('Escape closes an open disclosure and returns focus to its summary', async ({ page }) => {
  const desk: Desk = { review: EXECUTED_REVIEW, record: RECORDED_ONCE, executions: 0, denials: 0 }
  await stub(page, desk)
  await page.goto('/operator/reviews/41')
  for (const testId of ['operator-review-receipt-details', 'operator-review-proposal']) {
    const details = page.getByTestId(testId)
    const summary = details.locator('summary')
    await summary.focus()
    await page.keyboard.press('Enter')
    await expect(details).toHaveAttribute('open', '')
    await page.keyboard.press('Escape')
    await expect(details).not.toHaveAttribute('open', '')
    expect(await page.evaluate(() => document.activeElement?.tagName)).toBe('SUMMARY')
  }
})

test('opening Inspect the evidence by click or by keyboard keeps focus on its summary, never on a skip link', async ({ page }) => {
  const desk: Desk = { review: EXECUTED_REVIEW, record: RECORDED_ONCE, executions: 0, denials: 0 }
  await stub(page, desk)
  await page.goto('/operator/reviews/41')
  const details = page.getByTestId('operator-review-receipt-details')
  const summary = details.locator('summary')
  const focusOnSummary = () => page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null
    const skip = document.querySelector('.op-skip')
    return { tag: el?.tagName, inSkip: Boolean(skip && el && skip.contains(el)) }
  })
  await summary.click()
  await expect(details).toHaveAttribute('open', '')
  expect(await focusOnSummary()).toEqual({ tag: 'SUMMARY', inSkip: false })
  await summary.click()
  await expect(details).not.toHaveAttribute('open', '')
  await summary.focus()
  await page.keyboard.press('Enter')
  await expect(details).toHaveAttribute('open', '')
  expect(await focusOnSummary()).toEqual({ tag: 'SUMMARY', inSkip: false })
  // The operator skip links stay clipped to a 1px box unless one of them holds focus.
  const box = await page.locator('.op-skip').boundingBox()
  expect(box?.width ?? 0).toBeLessThanOrEqual(1)
})

test('reduced motion stills the spinner, chevrons and tab underline', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  const desk: Desk = { review: EXECUTED_REVIEW, record: RECORDED_ONCE, executions: 0, denials: 0 }
  await stub(page, desk)
  await page.goto('/operator/reviews/41')
  await expect(page.getByTestId('operator-proposed-credit')).toBeVisible()
  const moving = await page.evaluate(() => [...document.querySelectorAll('.operator-root *')]
    .filter(el => {
      const s = getComputedStyle(el)
      const t = parseFloat(s.transitionDuration.split(',')[0]) || 0
      const a = s.animationName !== 'none' && parseFloat(s.animationDuration) > 0
      return t > 0.01 || a
    })
    .map(el => `${el.tagName}.${(el as HTMLElement).className}`))
  expect(moving).toEqual([])
})
