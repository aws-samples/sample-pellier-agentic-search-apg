/**
 * The items a credit covers: photo, maker, order, date and each item's own
 * amount, then the total paid set against the proposed credit.
 *
 * "Returned" and "received" are said only when the client's record holds each
 * order's return state. The reconciliation is plain arithmetic in integer
 * cents: it says the credit matches the items, or by how much it does not.
 * On a phone the same list sits behind one summary line, so the decision is
 * not pushed below the fold.
 */
import { closeOnEscape } from '../components/closeOnEscape'
import { ChevronDown, PackageCheck } from 'lucide-react'
import React from 'react'
import type { OperatorOrder, OperatorReview } from '../../services/operator'
import OrderThumb from '../components/OrderThumb'
import { useNarrowDesk } from '../hooks/useNarrowDesk'
import { shortDate } from './ClientBook'
import { formatCents, reconcile, returnSummary, type Reconciliation } from './caseFacts'

interface Props {
  review: OperatorReview
  orders: OperatorOrder[]
  /** Each order's return state, read from the client record by order id. */
  statuses: ReadonlyMap<number, OperatorOrder['returnStatus']>
}

function totalLabel(count: number): string {
  if (count === 1) return 'Total paid for this item'
  return count === 2 ? 'Total paid for both items' : `Total paid for all ${count} items`
}

function reconciledLine(check: Reconciliation): string | null {
  if (check.creditCents === null || check.state === 'unknown') return null
  const credit = formatCents(check.creditCents)
  const paid = formatCents(check.totalCents)
  if (check.state === 'matches') return `Matches the ${credit} proposed credit.`
  const gap = formatCents(Math.abs(check.differenceCents))
  return `The proposed credit is ${gap} ${check.differenceCents > 0 ? 'more' : 'less'} than the ${paid} paid.`
}

const ItemRow: React.FC<{ order: OperatorOrder }> = ({ order }) => (
  <li className="op-item">
    <OrderThumb src={order.imageUrl} name={order.productName} size="lg" />
    <div className="op-item-body">
      <p className="op-item-title">{order.productName}</p>
      <p className="op-item-sub">
        <span>{order.brand}</span>
        <span>Order #{order.orderId}</span>
        {shortDate(order.placedAt) ? <span>{shortDate(order.placedAt)}</span> : null}
        {order.quantity > 1 ? <span>Quantity {order.quantity}</span> : null}
      </p>
    </div>
    <span className="op-item-amount">${order.amountPaid}</span>
  </li>
)

const ItemList: React.FC<{ orders: OperatorOrder[]; check: Reconciliation }> = ({ orders, check }) => {
  const line = reconciledLine(check)
  return (
    <>
      <ul className="op-items-list">
        {orders.map(order => <ItemRow key={order.orderId} order={order} />)}
      </ul>
      <div className="op-items-total" data-testid="operator-review-total">
        <span>{totalLabel(orders.length)}</span>
        <strong>{formatCents(check.totalCents)}</strong>
      </div>
      {line ? <p className="op-items-reconciled" data-state={check.state} data-testid="operator-review-reconciled">{line}</p> : null}
    </>
  )
}

const NoOrders: React.FC<{ review: OperatorReview }> = ({ review }) => {
  const named = review.recommendation.items ?? []
  return (
    <p className="op-note">
      {review.policyCheckProbe
        ? 'Probe data. This credit covers no order.'
        : named.length > 0 ? named.join(' and ') : 'No order was named for this credit.'}
    </p>
  )
}

const ReturnedItems: React.FC<Props> = ({ review, orders, statuses }) => {
  const narrow = useNarrowDesk()
  const withStatus = orders.map(order => ({ ...order, returnStatus: statuses.get(order.orderId) ?? order.returnStatus }))
  const summary = returnSummary(withStatus)
  const check = reconcile(orders, review.amountCents)
  const title = summary ? 'Returned items' : 'Items this credit covers'
  if (orders.length === 0) {
    return (
      <section className="op-items" aria-labelledby="op-items-title" data-testid="operator-review-items">
        <h2 id="op-items-title" className="op-items-title">{title}</h2>
        <NoOrders review={review} />
      </section>
    )
  }
  const head = (
    <>
      <h2 id="op-items-title" className="op-items-title">{title}</h2>
      {summary ? <span className="op-items-state"><PackageCheck size={16} strokeWidth={1.6} aria-hidden />{summary}</span> : null}
    </>
  )
  if (narrow) {
    return (
      <section className="op-items" aria-labelledby="op-items-title" data-testid="operator-review-items" data-layout="compact">
        <details className="op-items-fold" onKeyDown={closeOnEscape}>
          <summary className="op-items-summary">
            <span className="op-items-stack" aria-hidden="true">
              {orders.slice(0, 3).map(order => <OrderThumb key={order.orderId} src={order.imageUrl} name={order.productName} />)}
            </span>
            <span className="op-items-brief">
              <h2 className="op-items-brief-title" id="op-items-title">{title}</h2>
              <span className="op-items-brief-line">
                {orders.map(order => `${order.productName} $${order.amountPaid}`).join(' + ')}
              </span>
            </span>
            <ChevronDown size={16} className="op-items-chev" aria-hidden />
          </summary>
          <div className="op-items-head">{summary ? <span className="op-items-state"><PackageCheck size={16} strokeWidth={1.6} aria-hidden />{summary}</span> : null}</div>
          <ItemList orders={orders} check={check} />
        </details>
      </section>
    )
  }
  return (
    <section className="op-items" aria-labelledby="op-items-title" data-testid="operator-review-items">
      <div className="op-items-head">{head}</div>
      <ItemList orders={orders} check={check} />
    </section>
  )
}

export default ReturnedItems
