/**
 * Jessica's case as the desk's API returns it, for the recorded screenshots.
 *
 * The numbers are the seed's: the Waffle Bath Robe, Sage ($64) and the Reed
 * Diffuser ($36) went back, 10000 cents together, no credit recorded. The
 * investigation stream carries the same `step` shape `services/operator_graph.py`
 * emits, with the findings its templates compute.
 */

export const ACTION_HASH = 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90'
export const WRITE_KEY = `operator-review:41:${ACTION_HASH.slice(0, 32)}`

export const NADIA_ME = {
  user_id: 'sub-nadia',
  email: 'nadia@pellier.example.com',
  given_name: 'nadia',
  username: 'nadia',
  sign_in_method: 'cognito',
}

export const BOOK = {
  clients: [
    { customerId: 'CUST-JESSICA', slug: 'jessica', name: 'Jessica Nakamura', personaId: 'jessica', openRequests: 1, openRequest: 'Two items went back, no credit yet', openRequestStatus: 'open', lastOrder: { productName: 'Waffle Bath Robe, Sage', placedAt: '2026-08-31T10:00:00Z' } },
    { customerId: 'CUST-THEO', slug: 'theo', name: 'Theo Lindqvist', personaId: 'theo', openRequests: 1, openRequest: 'Wabi-Sabi Bowl arrived chipped', openRequestStatus: 'open', lastOrder: { productName: 'Wabi-Sabi Bowl', placedAt: '2026-09-28T10:00:00Z' } },
    { customerId: 'CUST-ANNA', slug: 'anna', name: 'Anna Berg', personaId: 'anna', openRequests: 0, openRequest: null, openRequestStatus: null, lastOrder: { productName: 'Stoneware Pour-Over Set', placedAt: '2026-09-12T10:00:00Z' } },
    { customerId: 'CUST-MARCO', slug: 'marco', name: 'Marco Delgado', personaId: 'marco', openRequests: 0, openRequest: null, openRequestStatus: null, lastOrder: { productName: 'Hadley Linen Shirt', placedAt: '2026-09-20T10:00:00Z' } },
  ],
  total: 4,
  openRequests: 2,
}

const ORDERS = [
  { orderId: 301, productId: '42', productName: 'Waffle Bath Robe, Sage', brand: 'NestWell', amountPaidCents: 6400, amountPaid: '64.00', quantity: 1, placedAt: '2026-08-31T10:00:00Z', imageUrl: '/products/house-waffle-bath-robe-sage.png', returnStatus: 'received', returned: true, creditId: null },
  { orderId: 302, productId: '25', productName: 'Reed Diffuser', brand: 'Pellier', amountPaidCents: 3600, amountPaid: '36.00', quantity: 1, placedAt: '2026-08-31T10:00:00Z', imageUrl: '/products/anna-reed-diffuser.png', returnStatus: 'received', returned: true, creditId: null },
  { orderId: 303, productId: '31', productName: 'Stoneware Pour-Over Set', brand: 'Pellier', amountPaidCents: 5800, amountPaid: '58.00', quantity: 1, placedAt: '2026-06-06T10:00:00Z', imageUrl: '/products/theo-stoneware-pour-over-set.png', returnStatus: null, returned: false, creditId: null },
  { orderId: 304, productId: '43', productName: 'Quilted Silk Vest', brand: 'Pellier', amountPaidCents: 12900, amountPaid: '129.00', quantity: 1, placedAt: '2026-03-08T10:00:00Z', imageUrl: '/products/house-quilted-silk-vest.png', returnStatus: null, returned: false, creditId: null },
  { orderId: 305, productId: '50', productName: 'Oat Merino Crew', brand: 'EcoThread', amountPaidCents: 10800, amountPaid: '108.00', quantity: 1, placedAt: '2025-12-08T10:00:00Z', imageUrl: '/products/house-oat-merino-crew.png', returnStatus: null, returned: false, creditId: null },
]

export const RECORD = {
  dataSource: 'Local PostgreSQL',
  client: { customerId: 'CUST-JESSICA', slug: 'jessica', name: 'Jessica Nakamura', personaId: 'jessica', openTicketCount: 1, returnedCount: 2, creditBalanceCents: 0, creditBalance: '0.00' },
  orders: ORDERS,
  tickets: [{
    ticketId: 'TKT-2026-3015', subject: 'Two items went back, no credit yet', status: 'open', channel: 'chat',
    lastNote: 'Sent back the Waffle Bath Robe, Sage and the Reed Diffuser last week. Both were received. No store credit has been recorded.',
    openedAt: '2026-09-26T10:00:00Z', resolvedAt: null,
  }],
  credits: [],
  reviews: [] as unknown[],
  requests: [] as unknown[],
}

/** Jessica's own chat request: no amount, and nothing for a person to approve. */
export const OPEN_REQUEST = {
  requestId: 40, customerId: 'CUST-JESSICA', customerName: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica',
  status: 'open', issue: 'Jessica asks for a store credit for the robe and the diffuser she sent back.',
  answeredByReviewId: null, investigationTurnId: null, sourceTurnId: 'turn-chat-1',
  requestedBySub: 'sub-jessica', requesterKind: 'shopper', requestedAt: '2026-10-04T14:55:00Z',
}

/** The same request once Investigate answered it with review 41. */
export const ANSWERED_REQUEST = {
  ...OPEN_REQUEST, status: 'answered', answeredByReviewId: 41, investigationTurnId: 'turn-investigation-1',
}

const BASE_REVIEW = {
  reviewId: 41, customerId: 'CUST-JESSICA', customerName: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica',
  action: 'give_store_credit',
  parameters: { customer_id: 'CUST-JESSICA', amount_cents: 10000, reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).' },
  amountCents: 10000, amount: '100.00', reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).',
  sourceTurnId: 'turn-investigation-1', orderIds: [301, 302], issue: 'Two items went back, no credit recorded.',
  recommendation: { primaryAction: 'give_store_credit', rationale: 'Two items went back, no credit recorded.', items: ['Waffle Bath Robe, Sage', 'Reed Diffuser'] },
  actionHash: ACTION_HASH, requestedBySub: 'sub-nadia', requesterKind: 'operator', requestedAt: '2026-10-04T15:00:00Z',
  policyCheckProbe: false,
}

export const PENDING_REVIEW = {
  ...BASE_REVIEW, status: 'pending', humanState: 'confirmation_required',
  assurance: { human: 'CONFIRMATION_REQUIRED', policy: 'PENDING', aurora: 'NOT_EVALUATED', evidence: 'PENDING' },
  executionTurnId: null, execution: null, decidedBy: null, decidedByName: null, decidedAt: null,
}

export const APPROVED_REVIEW = {
  ...PENDING_REVIEW, status: 'approved', humanState: 'confirmed', decidedBy: 'sub-nadia', decidedByName: 'nadia',
  decidedAt: '2026-10-04T15:02:00Z',
  assurance: { human: 'CONFIRMED', policy: 'PENDING', aurora: 'NOT_EVALUATED', evidence: 'PENDING' },
}

export const EXECUTED_REVIEW = {
  ...APPROVED_REVIEW, executionTurnId: 'turn-execution-1',
  assurance: { human: 'CONFIRMED', policy: 'ALLOW', aurora: 'PERMITTED', evidence: 'RECEIPTED' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
    notes: { policy: 'The Gateway answered: allowed, 2026-10-04 15:04 UTC. The call went through and the tool ran, and the engine read just before the call was under ENFORCE, so AgentCore Policy permitted it. tool_audit and store_credits show what ran and what was paid.' },
    lastAttempt: {
      outcome: 'allowed', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'ALLOW', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: null, detail: null,
      label: 'The Gateway answered: allowed',
    },
    attempts: [] as Array<Record<string, unknown>>,
  },
}

/**
 * One entry of `approvals.attempts` as the serializer sends it: the attempt's
 * own fields plus `replay` and `creditId` from the result the desk held.
 */
export function attemptEntry(
  outcome: 'denied' | 'allowed', at: string, extra: { replay?: boolean; creditId?: number | null } = {},
) {
  return {
    outcome, at, idempotencyKey: WRITE_KEY, rail: 'gateway-mcp', policy: outcome === 'denied' ? 'DENY' : 'ALLOW',
    engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1', policyDigest: null,
    detail: outcome === 'denied' ? 'Tool call not allowed' : null,
    label: `The Gateway answered: ${outcome}`, replay: extra.replay ?? false, creditId: extra.creditId ?? null,
  }
}

/** A review with its attempt history set, leaving its other execution fields alone. */
export function withAttempts(review: { execution: Record<string, unknown> | null }, attempts: Array<Record<string, unknown>>) {
  return { ...review, execution: { ...review.execution, attempts } }
}

export const RECORDED_ONCE = {
  idempotencyKey: WRITE_KEY, creditRows: 1, creditIds: [12], amountCents: 10000, auditRows: 1, auditIds: [4051],
  appliedAuditRows: 1, appliedAuditIds: [4051], auditCaller: 'gateway', readable: true,
}

export function detail(review: Record<string, unknown>, record: Record<string, unknown> | null = null) {
  return {
    review,
    client: { customerId: 'CUST-JESSICA', name: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica' },
    // The API's hydrated order carries no return state or credit link; the client record does.
    orders: ORDERS.slice(0, 2).map(({ returnStatus: _status, returned: _returned, creditId: _credit, ...order }) => order),
    record,
  }
}

const step = (id: string, label: string, status: string, extra: Record<string, unknown> = {}) => ({
  type: 'step', id, label, status, tags: id === 'advisor' ? ['Advisor', 'Approval'] : id === 'investigator' ? ['Investigator'] : ['Aurora'],
  builder: { tool: id.startsWith('get_') ? id : null, rail: 'in-process', agent: id === 'advisor' ? 'advisor' : 'investigator' },
  ...extra,
})

export const INVESTIGATION_EVENTS: Array<[string, unknown]> = [
  ['status', { type: 'status', turnId: 'turn-investigation-1', label: 'Investigator reads the case' }],
  ['step', step('investigator', 'Investigator reads the case', 'running')],
  ['step', step('get_tickets', "Reading Jessica's tickets", 'running')],
  ['step', step('get_tickets', "Reading Jessica's tickets", 'done', { finding: '1 open ticket: Two items went back, no credit yet', builder: { tool: 'get_tickets', rail: 'in-process', duration_ms: 42, audit_id: 4048, agent: 'investigator' } })],
  ['step', step('get_orders', "Reading Jessica's orders", 'running')],
  ['step', step('get_orders', "Reading Jessica's orders", 'done', { finding: '5 orders on file, $395.00 paid', builder: { tool: 'get_orders', rail: 'in-process', duration_ms: 38, audit_id: 4049, agent: 'investigator' } })],
  ['step', step('get_store_credits', "Reading Jessica's store credits", 'running')],
  ['step', step('get_store_credits', "Reading Jessica's store credits", 'done', { finding: 'No store credit recorded', builder: { tool: 'get_store_credits', rail: 'in-process', duration_ms: 19, audit_id: 4050, agent: 'investigator' } })],
  ['step', step('get_return_policy', 'Reading the return policy', 'running')],
  ['step', step('get_return_policy', 'Reading the return policy', 'done', { finding: '30-day returns for Home', builder: { tool: 'get_return_policy', rail: 'in-process', duration_ms: 21, audit_id: 4051, agent: 'investigator' } })],
  ['step', step('investigator', 'Investigator reads the case', 'done', { finding: '3 things the records show, 1 missing', builder: { tool: null, rail: 'in-process', duration_ms: 4200, agent: 'investigator' } })],
  ['step', step('advisor', 'Advisor proposes a credit', 'running')],
]

export const ANSWER = {
  type: 'answer', turnId: 'turn-investigation-1', customerId: 'CUST-JESSICA', status: 'complete',
  investigation: {
    facts: [
      'Jessica ordered the Waffle Bath Robe, Sage for $64.00 and the Reed Diffuser for $36.00 on the same day.',
      'Her open ticket says both items went back and were received.',
      'Home items can be returned within 30 days for a refund to the original payment.',
    ],
    missing: ['No store credit is recorded for the two returned items.'],
  },
  advisor: 'A $100.00 store credit is proposed for the robe and the diffuser; a person must approve it before anything is written.',
  proposal: { reviewId: 41, customerId: 'CUST-JESSICA', amountCents: 10000, amount: '100.00', reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).', orderIds: [301, 302], actionHash: ACTION_HASH, idempotencyKey: WRITE_KEY, status: 'pending' },
  graph: { graphId: 'operator-investigation-v2', pattern: 'strands-graph', execution: 'in-process', modelId: 'global.anthropic.claude-sonnet-5-5', nodes: [{ nodeId: 'investigator', status: 'completed', durationMs: 4200 }, { nodeId: 'advisor', status: 'completed', durationMs: 2900 }], durationMs: 7100 },
  error: null,
}

export const INVESTIGATION_TAIL: Array<[string, unknown]> = [
  ['step', step('advisor', 'Advisor proposes a credit', 'done', { finding: '$100.00 credit proposed for 2 returned items, waiting for approval', builder: { tool: null, rail: 'in-process', duration_ms: 2900, agent: 'advisor' } })],
  ['answer', ANSWER],
  ['complete', { ...ANSWER, type: 'complete' }],
]

export function sse(events: Array<[string, unknown]>): string {
  return events.map(([kind, data]) => `event: ${kind}\ndata: ${JSON.stringify(data)}\n\n`).join('')
}
