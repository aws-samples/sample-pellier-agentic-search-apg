/**
 * Jessica's case as the API returns it, for the desk's unit tests and the
 * recorded e2e screenshots. The numbers are the seed's: the robe ($64) and
 * the diffuser ($36) went back, 10000 cents together, no credit recorded.
 */
import type {
  InvestigationAnswer,
  OperatorBook,
  OperatorClientRecord,
  OperatorCreditRequest,
  OperatorOrder,
  OperatorReview,
  OperatorReviewDetail,
  OperatorReviewQueue,
} from '../services/operator'
import type { TurnStep } from '../components/turn/turnTypes'

export const ACTION_HASH = 'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90'
export const WRITE_KEY = `operator-review:41:${ACTION_HASH.slice(0, 32)}`

export const BOOK: OperatorBook = {
  clients: [
    {
      customerId: 'CUST-JESSICA', slug: 'jessica', name: 'Jessica Nakamura', personaId: 'jessica',
      openRequests: 1, openRequest: 'Two items went back, no credit yet', openRequestStatus: 'open',
      lastOrder: { productName: 'Waffle Bath Robe, Sage', placedAt: '2026-08-31T10:00:00Z' },
    },
    {
      customerId: 'CUST-THEO', slug: 'theo', name: 'Theo Lindqvist', personaId: 'theo',
      openRequests: 1, openRequest: 'Wabi-Sabi Bowl arrived chipped', openRequestStatus: 'open',
      lastOrder: { productName: 'Wabi-Sabi Bowl', placedAt: '2026-09-28T10:00:00Z' },
    },
    {
      customerId: 'CUST-ANNA', slug: 'anna', name: 'Anna Berg', personaId: 'anna',
      openRequests: 0, openRequest: null, openRequestStatus: null,
      lastOrder: { productName: 'Stoneware Pour-Over Set', placedAt: '2026-09-12T10:00:00Z' },
    },
    {
      customerId: 'CUST-MARCO', slug: 'marco', name: 'Marco Delgado', personaId: 'marco',
      openRequests: 0, openRequest: null, openRequestStatus: null,
      lastOrder: { productName: 'Hadley Linen Shirt', placedAt: '2026-09-20T10:00:00Z' },
    },
  ],
  total: 4,
  openRequests: 2,
}

export const RECORD: OperatorClientRecord = {
  dataSource: 'Local PostgreSQL',
  client: {
    customerId: 'CUST-JESSICA', slug: 'jessica', name: 'Jessica Nakamura', personaId: 'jessica',
    openTicketCount: 1, returnedCount: 2, creditBalanceCents: 0, creditBalance: '0.00',
  },
  orders: [
    { orderId: 301, productId: '42', productName: 'Waffle Bath Robe, Sage', brand: 'NestWell', amountPaidCents: 6400, amountPaid: '64.00', quantity: 1, placedAt: '2026-08-31T10:00:00Z', imageUrl: '/products/house-waffle-bath-robe-sage.png', returnStatus: 'received', returned: true, creditId: null },
    { orderId: 302, productId: '25', productName: 'Reed Diffuser', brand: 'Pellier', amountPaidCents: 3600, amountPaid: '36.00', quantity: 1, placedAt: '2026-08-31T10:00:00Z', imageUrl: '/products/anna-reed-diffuser.png', returnStatus: 'received', returned: true, creditId: null },
    { orderId: 303, productId: '31', productName: 'Stoneware Pour-Over Set', brand: 'Pellier', amountPaidCents: 5800, amountPaid: '58.00', quantity: 1, placedAt: '2026-06-06T10:00:00Z', imageUrl: '/products/theo-stoneware-pour-over-set.png', returnStatus: null, returned: false, creditId: null },
    { orderId: 304, productId: '43', productName: 'Quilted Silk Vest', brand: 'Pellier', amountPaidCents: 12900, amountPaid: '129.00', quantity: 1, placedAt: '2026-03-08T10:00:00Z', imageUrl: '/products/house-quilted-silk-vest.png', returnStatus: null, returned: false, creditId: null },
    { orderId: 305, productId: '50', productName: 'Oat Merino Crew', brand: 'EcoThread', amountPaidCents: 10800, amountPaid: '108.00', quantity: 1, placedAt: '2025-12-08T10:00:00Z', imageUrl: '/products/house-oat-merino-crew.png', returnStatus: null, returned: false, creditId: null },
  ],
  tickets: [
    {
      ticketId: 'TKT-2026-3015', subject: 'Two items went back, no credit yet', status: 'open', channel: 'chat',
      lastNote: 'Sent back the Waffle Bath Robe, Sage and the Reed Diffuser last week. Both were received. No store credit has been recorded.',
      openedAt: '2026-09-26T10:00:00Z', resolvedAt: null,
    },
  ],
  credits: [],
  reviews: [],
  requests: [],
}

/** Jessica's own chat request: no amount, and nothing for a person to approve. */
export const OPEN_REQUEST: OperatorCreditRequest = {
  requestId: 40, customerId: 'CUST-JESSICA', customerName: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica',
  status: 'open', issue: 'Jessica asks for a store credit for the robe and the diffuser she sent back.',
  answeredByReviewId: null, investigationTurnId: null, sourceTurnId: 'turn-chat-1',
  requestedBySub: 'sub-jessica', requesterKind: 'shopper', requestedAt: '2026-10-04T14:55:00Z',
}

export const ANSWERED_REQUEST: OperatorCreditRequest = {
  ...OPEN_REQUEST, status: 'answered', answeredByReviewId: 41, investigationTurnId: 'turn-investigation-1',
}

export const PENDING_REVIEW: OperatorReview = {
  reviewId: 41, customerId: 'CUST-JESSICA', customerName: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica',
  action: 'give_store_credit',
  parameters: { customer_id: 'CUST-JESSICA', amount_cents: 10000, reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).' },
  amountCents: 10000, amount: '100.00', reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).',
  status: 'pending', humanState: 'confirmation_required',
  assurance: { human: 'CONFIRMATION_REQUIRED', policy: 'PENDING', aurora: 'NOT_EVALUATED', evidence: 'PENDING' },
  sourceTurnId: 'turn-investigation-1', executionTurnId: null, execution: null,
  orderIds: [301, 302], issue: 'Two items went back, no credit recorded.',
  recommendation: { primaryAction: 'give_store_credit', rationale: 'Two items went back, no credit recorded.', items: ['Waffle Bath Robe, Sage', 'Reed Diffuser'] },
  actionHash: ACTION_HASH, decidedBy: null, decidedByName: null, requestedBySub: 'sub-nadia', requesterKind: 'operator',
  requestedAt: '2026-10-04T15:00:00Z', decidedAt: null, policyCheckProbe: false,
}

export const APPROVED_REVIEW: OperatorReview = {
  ...PENDING_REVIEW, status: 'approved', humanState: 'confirmed', decidedBy: 'sub-nadia', decidedByName: 'nadia',
  decidedAt: '2026-10-04T15:02:00Z',
  assurance: { human: 'CONFIRMED', policy: 'PENDING', aurora: 'NOT_EVALUATED', evidence: 'PENDING' },
}

export const EXECUTED_REVIEW: OperatorReview = {
  ...APPROVED_REVIEW, executionTurnId: 'turn-execution-1',
  assurance: { human: 'CONFIRMED', policy: 'ALLOW', aurora: 'PERMITTED', evidence: 'RECEIPTED' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
    notes: { policy: 'The Gateway answered: allowed, 2026-10-04 15:04 UTC. The call went through and the tool ran, and the engine read just before the call was under ENFORCE, so AgentCore Policy permitted it. tool_audit and store_credits show what ran and what was paid.' },
    lastAttempt: {
      outcome: 'allowed', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'ALLOW', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: `sha256:${'d'.repeat(64)}`, detail: null,
      label: 'The Gateway answered: allowed',
    },
    attempts: [{
      outcome: 'allowed', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'ALLOW', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: `sha256:${'d'.repeat(64)}`, detail: null,
      label: 'The Gateway answered: allowed',
      replay: false, creditId: 12,
    }],
  },
}

/**
 * Jessica's credit as the story goes: Cedar denied the first Execute, the second
 * was allowed and paid credit 12, and a Replay with the same key applied nothing.
 * The history is what `approvals.attempts` holds; `lastAttempt` is the newest.
 */
const ENGINE = { engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1', policyDigest: `sha256:${'d'.repeat(64)}` }
export const PAID_AFTER_DENIAL_REVIEW: OperatorReview = {
  ...EXECUTED_REVIEW,
  execution: {
    ...EXECUTED_REVIEW.execution!,
    attempts: [
      {
        outcome: 'denied', at: '2026-10-04T15:03:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp', policy: 'DENY',
        ...ENGINE, detail: 'Tool call not allowed due to policy enforcement', label: 'The Gateway answered: denied',
        replay: false, creditId: null,
      },
      {
        outcome: 'allowed', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp', policy: 'ALLOW',
        ...ENGINE, detail: null, label: 'The Gateway answered: allowed', replay: false, creditId: 12,
      },
      {
        outcome: 'allowed', at: '2026-10-04T15:05:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp', policy: 'ALLOW',
        ...ENGINE, detail: null, label: 'The Gateway answered: allowed', replay: true, creditId: 12,
      },
    ],
  },
}

/**
 * The same review re-read after an attempt Cedar denied: no credit and no
 * audit row for the key, and the Gateway's answer stored on the review.
 */
export const DENIED_ON_RELOAD: OperatorReview = {
  ...EXECUTED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'DENY', aurora: 'NOT_REACHED', evidence: 'POLICY_PROOF' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: null,
    notes: { policy: 'The Gateway answered: denied, 2026-10-04 15:04 UTC. AgentCore Policy denied it before the tool ran (forbid policies naming this action just before the call: credit_limit_forbid). tool_audit and store_credits show what ran and what was paid.' },
    lastAttempt: {
      outcome: 'denied', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'DENY', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: `sha256:${'d'.repeat(64)}`, detail: 'Tool call not allowed due to policy enforcement',
      label: 'The Gateway answered: denied',
    },
    attempts: [{
      outcome: 'denied', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'DENY', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: `sha256:${'d'.repeat(64)}`, detail: 'Tool call not allowed due to policy enforcement',
      label: 'The Gateway answered: denied',
      replay: false, creditId: null,
    }],
  },
}

/**
 * The same review re-read after an attempt that wrote nothing and left no
 * stored answer: no credit, no audit row and no last attempt for the key.
 */
/** The desk refused to send the call, so nothing ran and the key holds no row. */
export const UNWRITTEN_REVIEW: OperatorReview = {
  ...EXECUTED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'NOT_EVALUATED', aurora: 'NOT_REACHED', evidence: 'NO_EXECUTION' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: null,
    notes: { policy: 'Refused by the desk: missing AGENTCORE_GATEWAY_URL, 2026-10-04 15:04 UTC. The desk sent nothing to the Gateway. tool_audit and store_credits show what ran and what was paid.' },
    lastAttempt: {
      outcome: 'refused', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'refused',
      policy: 'NOT_EVALUATED', engineMode: null, matchingForbids: [], policyEngineId: null,
      policyDigest: null, detail: 'missing AGENTCORE_GATEWAY_URL',
      label: 'Refused by the desk: missing AGENTCORE_GATEWAY_URL',
    },
    attempts: [{
      outcome: 'refused', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'refused',
      policy: 'NOT_EVALUATED', engineMode: null, matchingForbids: [], policyEngineId: null,
      policyDigest: null, detail: 'missing AGENTCORE_GATEWAY_URL',
      label: 'Refused by the desk: missing AGENTCORE_GATEWAY_URL',
      replay: null, creditId: null,
    }],
  },
}

/** An execution began and no answer is stored for it: nothing settles the key. */
export const NO_ANSWER_STORED_REVIEW: OperatorReview = {
  ...EXECUTED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'NOT_RECORDED', aurora: 'OUTCOME_UNKNOWN', evidence: 'PENDING' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: null,
    notes: { policy: 'No answer from the Gateway is stored for this attempt. The tool_audit and store_credits rows for this key are all the record there is.' },
    lastAttempt: null,
    attempts: [],
  },
}

/** Read while Execute is out: the call is stored as sent, with no answer yet. */
export const IN_FLIGHT_REVIEW: OperatorReview = {
  ...EXECUTED_REVIEW,
  assurance: { human: 'CONFIRMED', policy: 'PENDING', aurora: 'OUTCOME_UNKNOWN', evidence: 'PENDING' },
  execution: {
    executionTurnId: 'turn-execution-1', idempotencyKey: WRITE_KEY, rail: null,
    notes: { policy: 'Sent, no answer stored yet, 2026-10-04 15:04 UTC. No answer had come back when this was read. tool_audit and store_credits show what ran and what was paid.' },
    lastAttempt: {
      outcome: 'started', at: '2026-10-04T15:04:00+00:00', idempotencyKey: WRITE_KEY, rail: 'gateway-mcp',
      policy: 'PENDING', engineMode: 'ENFORCE', matchingForbids: ['credit_limit_forbid'], policyEngineId: 'engine-1',
      policyDigest: `sha256:${'d'.repeat(64)}`, detail: null, label: 'Sent, no answer stored yet',
    },
    attempts: [],
  },
}

/**
 * The Lab 4 policy check's over-limit review, re-read after the check sent it:
 * probe data that covers no order, confirmed by the check itself, denied.
 */
export const PROBE_REVIEW: OperatorReview = {
  ...DENIED_ON_RELOAD, reviewId: 57, amountCents: 10001, amount: '100.01',
  parameters: { customer_id: 'CUST-JESSICA', amount_cents: 10001, reason: 'Over-limit probe for the Lab 4 policy check' },
  reason: 'Over-limit probe for the Lab 4 policy check', orderIds: [], sourceTurnId: null,
  issue: 'Lab 4 over-limit probe: covers no order',
  recommendation: { primaryAction: 'give_store_credit', rationale: 'Lab 4 over-limit probe: covers no order' },
  decidedBy: 'lab4-policy-check', decidedByName: 'lab4-policy-check', policyCheckProbe: true,
}

/**
 * The orders a review's detail carries. The API's hydrated order has no return state
 * and no credit link, so neither does this: those come from the client record.
 */
export const DETAIL_ORDERS: OperatorOrder[] = RECORD.orders.slice(0, 2).map(
  ({ returnStatus: _returnStatus, returned: _returned, creditId: _creditId, ...order }) => order,
)

export function detail(review: OperatorReview, record: OperatorReviewDetail['record'] = null): OperatorReviewDetail {
  return {
    review,
    client: { customerId: 'CUST-JESSICA', name: 'Jessica Nakamura', slug: 'jessica', personaId: 'jessica' },
    orders: DETAIL_ORDERS,
    record,
  }
}

export const RECORDED_ONCE = {
  idempotencyKey: WRITE_KEY, creditRows: 1, creditIds: [12], amountCents: 10000, auditRows: 1, auditIds: [4051],
  appliedAuditRows: 1, appliedAuditIds: [4051], auditCaller: 'gateway', readable: true,
}

export const NOTHING_WRITTEN = {
  idempotencyKey: WRITE_KEY, creditRows: 0, creditIds: [], amountCents: null, auditRows: 0, auditIds: [],
  appliedAuditRows: 0, appliedAuditIds: [], auditCaller: null, readable: true,
}

/** A transient failure, then the credit: two audit rows for the key, one of them the write. */
export const RECORDED_AFTER_A_FAILED_ATTEMPT = {
  ...RECORDED_ONCE, auditRows: 2, auditIds: [4050, 4051],
}

/** The credit committed and its receipt write failed: no audit row for the key. */
export const RECEIPT_MISSING_RECORD = {
  ...RECORDED_ONCE, auditRows: 0, auditIds: [], appliedAuditRows: 0, appliedAuditIds: [], auditCaller: null,
}

export const QUEUE: OperatorReviewQueue = {
  reviews: [PENDING_REVIEW], requests: [], total: 1, pendingCount: 1, openRequestCount: 0,
}

export const STEPS: TurnStep[] = [
  { id: 'investigator', label: 'Investigator reads the case', status: 'running', tags: ['Investigator'], builder: { tool: null, rail: 'in-process', agent: 'investigator' } },
  { id: 'get_tickets', label: "Reading Jessica's tickets", status: 'done', finding: '1 open ticket: Two items went back, no credit yet', tags: ['Aurora'], builder: { tool: 'get_tickets', rail: 'in-process', duration_ms: 42, audit_id: 4048, agent: 'investigator' } },
  { id: 'get_orders', label: "Reading Jessica's orders", status: 'done', finding: '5 orders on file, $395.00 paid', tags: ['Aurora'], builder: { tool: 'get_orders', rail: 'in-process', duration_ms: 38, audit_id: 4049, agent: 'investigator' } },
  { id: 'get_store_credits', label: "Reading Jessica's store credits", status: 'done', finding: 'No store credit recorded', tags: ['Aurora'], builder: { tool: 'get_store_credits', rail: 'in-process', duration_ms: 19, audit_id: 4050, agent: 'investigator' } },
  { id: 'get_return_policy', label: 'Reading the return policy', status: 'done', finding: '30-day returns for Home', tags: ['Aurora'], builder: { tool: 'get_return_policy', rail: 'in-process', duration_ms: 21, audit_id: 4051, agent: 'investigator' } },
  { id: 'investigator', label: 'Investigator reads the case', status: 'done', finding: '3 things the records show, 1 missing', tags: ['Investigator'], builder: { tool: null, rail: 'in-process', duration_ms: 4200, agent: 'investigator' } },
  { id: 'advisor', label: 'Advisor proposes a credit', status: 'running', tags: ['Advisor', 'Approval'], builder: { tool: null, rail: 'in-process', agent: 'advisor' } },
  { id: 'advisor', label: 'Advisor proposes a credit', status: 'done', finding: '$100.00 credit proposed for 2 returned items, waiting for approval', tags: ['Advisor', 'Approval'], builder: { tool: null, rail: 'in-process', duration_ms: 2900, agent: 'advisor' } },
]

export const ANSWER: InvestigationAnswer = {
  turnId: 'turn-investigation-1', customerId: 'CUST-JESSICA', status: 'complete',
  investigation: {
    facts: [
      'Jessica ordered the Waffle Bath Robe, Sage for $64.00 and the Reed Diffuser for $36.00 on the same day.',
      'Her open ticket says both items went back and were received.',
      'Home items can be returned within 30 days for a refund to the original payment.',
    ],
    missing: ['No store credit is recorded for the two returned items.'],
  },
  advisor: 'A $100.00 store credit is proposed for the robe and the diffuser; a person must approve it before anything is written.',
  proposal: {
    reviewId: 41, customerId: 'CUST-JESSICA', amountCents: 10000, amount: '100.00',
    reason: 'Store credit for 2 returned items: Waffle Bath Robe, Sage (order 301); Reed Diffuser (order 302).', orderIds: [301, 302],
    actionHash: ACTION_HASH, idempotencyKey: WRITE_KEY, status: 'pending',
  },
  graph: {
    graphId: 'operator-investigation-v2', pattern: 'strands-graph', execution: 'in-process', modelId: 'global.anthropic.claude-sonnet-5-5',
    nodes: [{ nodeId: 'investigator', status: 'completed', durationMs: 4200 }, { nodeId: 'advisor', status: 'completed', durationMs: 2900 }],
    durationMs: 7100,
  },
  error: null,
}
