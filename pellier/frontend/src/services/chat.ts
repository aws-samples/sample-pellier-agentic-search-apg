/**
 * Chat Service - Connects to FastAPI Backend
 * Handles product search and AI chat functionality
 */

import { API_BASE_URL, apiFetch } from './apiBase'
import { refreshAuthTokens } from './authRefresh'
import { productsNamedInAnswer } from '../utils/answerCards'

export const CHAT_ERROR_CODES = [
  'policy_denied',
  'authentication_required',
  'access_not_permitted',
  'rate_limited',
  'request_timeout',
  'service_unavailable',
  'invalid_request',
  'stream_interrupted',
  'network_error',
  'request_failed',
] as const

export type ChatErrorCode = (typeof CHAT_ERROR_CODES)[number]

const CHAT_ERROR_CODE_SET = new Set<string>(CHAT_ERROR_CODES)
const STREAM_TIMEOUT_MS = 130_000
// Backend limits (pellier/backend/models/search.py): ChatRequest.conversation_history
// holds at most 50 entries and ChatMessage.content at most 8000 characters. Anything
// over either is a 422 on every later turn, so send the newest slice that fits.
const HISTORY_MAX_ENTRIES = 50
const HISTORY_CONTENT_MAX_CHARS = 8000

/** Cut to the backend limit, never between the two halves of an emoji's surrogate pair. */
function capHistoryContent(content: string): string {
  if (content.length <= HISTORY_CONTENT_MAX_CHARS) return content
  const lastKept = content.charCodeAt(HISTORY_CONTENT_MAX_CHARS - 1)
  const endsOnHighSurrogate = lastKept >= 0xd800 && lastKept <= 0xdbff
  return content.slice(0, HISTORY_CONTENT_MAX_CHARS - (endsOnHighSurrogate ? 1 : 0))
}

export class ChatServiceError extends Error {
  readonly code: ChatErrorCode
  readonly status?: number
  readonly retryable: boolean
  readonly referenceId?: string

  constructor(
    message: string,
    options: {
      code: ChatErrorCode
      status?: number
      retryable?: boolean
      referenceId?: string
    },
  ) {
    super(message)
    this.name = 'ChatServiceError'
    this.code = options.code
    this.status = options.status
    this.retryable = options.retryable ?? isRetryableCode(options.code)
    this.referenceId = options.referenceId
  }
}

function isRetryableCode(code: ChatErrorCode): boolean {
  return ![
    'policy_denied',
    'authentication_required',
    'invalid_request',
  ].includes(code)
}

function isChatErrorCode(value: unknown): value is ChatErrorCode {
  return typeof value === 'string' && CHAT_ERROR_CODE_SET.has(value)
}

function inferErrorCode(detail: string, status?: number): ChatErrorCode {
  const normalized = detail.toLowerCase()
  // Transport truth wins over prose matching. A reverse proxy, model runtime,
  // or expired session can all use words such as "AccessDenied" or "not
  // authorized"; none of those phrases alone proves that Pellier's active
  // AgentCore Policy produced a DENY decision. Structured stream errors already
  // carry an explicit `policy_denied` code and bypass this inference.
  if (
    status === 401 ||
    normalized.includes('invalid bearer') ||
    normalized.includes('expired token') ||
    normalized.includes('token expired') ||
    normalized.includes('401 unauthorized')
  ) {
    return 'authentication_required'
  }
  // A 403 is not a lapsed sign-in. The backend uses it for customer_scope_required,
  // operator_group_required and workshop_user_not_allowed, and the CloudFront firewall
  // answers with a bare 403 too. Signing in again would not change any of them.
  if (status === 403) {
    return 'access_not_permitted'
  }
  if (
    status === 429 ||
    normalized.includes('throttlingexception') ||
    normalized.includes('rate limit') ||
    normalized.includes('too many requests')
  ) {
    return 'rate_limited'
  }
  if (
    status === 408 ||
    status === 504 ||
    normalized.includes('timed out') ||
    normalized.includes('timeout')
  ) {
    return 'request_timeout'
  }
  if (
    status === 503 ||
    (status !== undefined && status >= 500) ||
    normalized.includes('service unavailable') ||
    normalized.includes('connection refused')
  ) {
    return 'service_unavailable'
  }
  const policyMarkers = [
    'authorizeactionexception',
    'accessdeniedexception',
    'explicit deny',
    'not authorized',
    'authorization failed',
    'not allowed due to policy',
    'policy enforcement',
    'access denied by policy',
  ]
  if (policyMarkers.some(marker => normalized.includes(marker))) {
    return 'policy_denied'
  }
  // 404 is NOT a wording problem. It means the route is not there — a wrong
  // backend target, a dev proxy pointed at the other branch's port, or a
  // half-started service. Classing it as invalid_request tells the shopper to
  // "adjust the request and send it again", so they retype a perfectly good
  // question while the real fault is infrastructure. Keep 400/422 (genuine
  // request validation) separate from a missing endpoint.
  if (status === 404) {
    return 'service_unavailable'
  }
  if (status === 400 || status === 422) {
    return 'invalid_request'
  }
  return 'request_failed'
}

function messageFromPayload(payload: unknown): string {
  if (typeof payload === 'string') return payload
  if (!payload || typeof payload !== 'object') return ''
  const record = payload as Record<string, unknown>
  for (const key of ['detail', 'message', 'error']) {
    if (typeof record[key] === 'string') return record[key]
  }
  return ''
}

async function errorFromResponse(response: Response): Promise<ChatServiceError> {
  let payload: unknown = null
  let raw = ''
  try {
    raw = await response.text()
    payload = raw ? JSON.parse(raw) : null
  } catch {
    payload = raw
  }
  const detail = messageFromPayload(payload) || `HTTP ${response.status}`
  return new ChatServiceError(detail, {
    code: inferErrorCode(detail, response.status),
    status: response.status,
  })
}

function errorFromStreamEvent(data: Record<string, unknown>): ChatServiceError {
  const detail = messageFromPayload(data) || 'The response stream failed.'
  const code = isChatErrorCode(data.code)
    ? data.code
    : inferErrorCode(detail)
  return new ChatServiceError(detail, {
    code,
    retryable:
      typeof data.retryable === 'boolean' ? data.retryable : undefined,
    referenceId:
      typeof data.reference_id === 'string' ? data.reference_id : undefined,
  })
}

export function normalizeChatError(error: unknown): ChatServiceError {
  if (error instanceof ChatServiceError) return error
  if (error instanceof Error && error.name === 'AbortError') {
    return new ChatServiceError('The response stream timed out.', {
      code: 'request_timeout',
    })
  }
  if (error instanceof TypeError) {
    return new ChatServiceError(error.message || 'Network request failed.', {
      code: 'network_error',
    })
  }
  const detail = error instanceof Error ? error.message : String(error || '')
  return new ChatServiceError(detail || 'The request failed.', {
    code: inferErrorCode(detail),
  })
}

/**
 * Get or create session ID for conversation persistence
 */
function getSessionId(): string {
  let sessionId = localStorage.getItem('pellier-session-id')
  if (!sessionId) {
    const random = crypto.getRandomValues(new Uint8Array(8))
    const suffix = Array.from(random, (byte) => byte.toString(16).padStart(2, '0')).join('')
    sessionId = `session-${Date.now()}-${suffix}`
    localStorage.setItem('pellier-session-id', sessionId)
  }
  return sessionId
}

function getAuthHeaders(): Record<string, string> {
  return { 'Content-Type': 'application/json' }
}

import type {
  ExecutionRail,
  RailDecision,
  RailDegradation,
} from '../shared/governedTypes'

export interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  timestamp: Date
  products?: ChatProduct[]
  suggestions?: string[]
}

export interface ChatProduct {
  id: number
  name: string
  price: number
  image: string
  category?: string
  rating?: number
  reviews?: number
  url?: string
  similarityScore?: number
  quantity?: number
  inStock?: boolean
  ownership?: 'owned'
  originalPrice?: number
  discountPercent?: number
}

export interface AgentExecution {
  agent_steps: Array<{agent: string, action: string, status: string, timestamp: number, duration_ms: number}>
  tool_calls: Array<{tool: string, params?: string, timestamp: number, duration_ms: number, status: string}>
  reasoning_steps: Array<{step: string, content: string, timestamp: number}>
  trace_id?: string | null
  traceIds?: string[]
  usage?: {
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    span_count: number
    source: string
  }
  total_duration_ms: number
  success_rate: number
  /** False when Strands' TracerProvider isn't SDK-backed. UI renders a
   * banner and disables the waterfall instead of synthesizing spans. */
  otel_enabled?: boolean
  /** Actionable failure string from the backend when otel_enabled is
   * false. Rendered verbatim. */
  reason?: string
}

export interface ChatResponse {
  response: string
  products: ChatProduct[]
  suggestions?: string[]
  agent_execution?: AgentExecution
  /**
   * Stable per-turn identifier minted server-side (`app.new_turn_id`).
   * Used to tie this exact turn to its evidence (Builder view, Operator review). Optional
   * because a turn served from smoke mode or an older backend emits none —
   * consumers must degrade to a session-scoped link rather than invent one.
   */
  turn_id?: string
  /** Session the turn belongs to, echoed back by the backend. */
  session_id?: string
  /** Rail that actually served the turn (`services/execution_rail.py`). */
  rail?: ExecutionRail
  /** Full rail decision, including degraded reasons. */
  railDecision?: RailDecision
  /** Present only when the governed rail was requested and unavailable. */
  degradation?: RailDegradation
  orchestrator_enabled?: boolean
  token_count?: number
  estimated_cost_usd?: number
  cost_breakdown?: {
    llm_cost?: number
    embedding_cost?: number
    token_source?: string
    pricing_source?: string
    rate_per_1k_tokens_usd?: number
    prompt_tokens?: number
    completion_tokens?: number
    usage_span_count?: number
  }
}

/**
 * Send a chat message with streaming support
 */
export async function sendChatMessageStreaming(
  query: string,
  conversationHistory: ChatMessage[] = [],
  onUpdate: (data: any) => void,
  workshopMode?: string,
  guardrailsEnabled?: boolean,
  customerId?: string | null,
  /**
   * Caller-owned cancellation, e.g. a component unmounting mid-stream.
   * Forwarded onto the internal controller so one `fetch` call still
   * answers to both the timeout below and the caller's own lifecycle.
   */
  signal?: AbortSignal,
  /**
   * How the agent gets its skills. `fixed` carries them in the prompt;
   * `on_demand` is the Builder view's flex, in-process only. The managed
   * rail ignores it and says so on its Router step.
   */
  skillMode: 'fixed' | 'on_demand' = 'fixed',
): Promise<ChatResponse> {
  const controller = new AbortController()
  const timeout = globalThis.setTimeout(() => controller.abort(), STREAM_TIMEOUT_MS)
  const forwardAbort = () => controller.abort()
  if (signal) {
    if (signal.aborted) controller.abort()
    else signal.addEventListener('abort', forwardAbort)
  }

  try {
    const post = () => apiFetch(`${API_BASE_URL}/api/chat/stream`, {
      method: 'POST',
      credentials: 'include',
      headers: { ...getAuthHeaders(), Accept: 'text/event-stream' },
      signal: controller.signal,
      body: JSON.stringify({
        message: query,
        conversation_history: conversationHistory.slice(-HISTORY_MAX_ENTRIES).map(msg => ({
          role: msg.role,
          content: capHistoryContent(msg.content),
          // Keep the last rendered cards available to the next turn so a
          // reference such as "that pair" retains exact product identity.
          // Backend tools still own any current price or stock answer.
          products: productsNamedInAnswer(msg.products ?? [], msg.content).map(product => ({
            id: product.id,
            name: product.name,
            price: product.price,
            category: product.category,
            ownership: product.ownership,
          })),
        })),
        session_id: getSessionId(),
        workshop_mode: workshopMode || null,
        guardrails_enabled: guardrailsEnabled || false,
        customer_id: customerId ?? null,
        skill_mode: skillMode,
      }),
    })

    let response = await post()
    if (response.status === 401 && await refreshAuthTokens('shopper').catch(() => false)) {
      response = await post()
    }
    if (!response.ok) {
      throw await errorFromResponse(response)
    }

    const reader = response.body?.getReader()
    if (!reader) {
      throw new ChatServiceError('The response did not include a stream.', {
        code: 'stream_interrupted',
      })
    }

    const decoder = new TextDecoder()
    let finalResponse: ChatResponse | null = null
    let lastContent = ''
    let streamError: ChatServiceError | null = null
    // Turn identity arrives on the first `turn_start` event, before any
    // content. Held here so the assembled response carries it even when
    // the terminal `complete` event omits it.
    let streamTurnId: string | null = null
    let streamSessionId: string | null = null

    const processLine = (line: string) => {
      if (!line.startsWith('data:')) return

      let data: Record<string, any>
      try {
        data = JSON.parse(line.slice(5).trimStart())
      } catch {
        return
      }

      onUpdate(data)
      if (data.type === 'error') {
        streamError = errorFromStreamEvent(data)
        return
      }
      if (data.type === 'content') {
        lastContent = data.content
      } else if (data.type === 'content_delta') {
        lastContent += data.delta
      } else if (data.type === 'turn_start') {
        // First event of the stream: the backend's turn identity. Captured
        // here so it is available even if the stream errors before
        // `complete` — a failed turn still has evidence worth linking to.
        if (typeof data.turn_id === 'string') streamTurnId = data.turn_id
        if (typeof data.session_id === 'string') streamSessionId = data.session_id
      } else if (data.type === 'complete') {
        finalResponse = {
          response: data.response?.response,
          products: data.response?.products || [],
          suggestions: data.response?.suggestions || [],
          agent_execution: data.response?.agent_execution,
          turn_id: data.response?.turn_id ?? streamTurnId ?? undefined,
          session_id: data.response?.session_id ?? streamSessionId ?? undefined,
          rail: data.response?.rail,
          railDecision: data.response?.railDecision,
          degradation: data.response?.degradation,
          orchestrator_enabled: data.response?.orchestrator_enabled,
          token_count: data.response?.token_count,
          estimated_cost_usd: data.response?.estimated_cost_usd,
          cost_breakdown: data.response?.cost_breakdown,
        }
      }
    }

    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''
      lines.forEach(processLine)
      if (streamError) {
        await reader.cancel()
        throw streamError
      }
    }

    buffer += decoder.decode()
    if (buffer.trim()) processLine(buffer)
    if (streamError) throw streamError
    if (!finalResponse) {
      throw new ChatServiceError(
        lastContent
          ? 'The response stream ended before it was confirmed complete.'
          : 'The response stream ended without a result.',
        { code: 'stream_interrupted' },
      )
    }

    return finalResponse
  } catch (error) {
    throw normalizeChatError(error)
  } finally {
    globalThis.clearTimeout(timeout)
    signal?.removeEventListener('abort', forwardAbort)
  }
}

/**
 * Health check for the backend.
 *
 * @param signal Optional abort signal. Pass one with a deadline: a health
 *   endpoint that hangs is indistinguishable from one that is healthy but
 *   slow, and a caller that waits forever reports the wrong answer forever.
 * @returns True only when the endpoint answered with a success status.
 */
export async function checkBackendHealth(
  signal?: AbortSignal,
): Promise<boolean> {
  try {
    const response = await apiFetch(`${API_BASE_URL}/api/health`, {
      method: 'GET',
      signal,
    })
    return response.ok
  } catch {
    return false
  }
}

/**
 * The turns the signed-in shopper sent from the terminal (`lab_run.py send`),
 * as the backend relays them: the recent ones first, then each new one live.
 * Every `data:` frame is one of `relay_turn`, `relay_event` or `relay_end`;
 * heartbeat comments carry no data. The shopper's sign-in cookie scopes the
 * stream to their own turns. Resolves when the stream ends and rejects when
 * the connection fails, so the caller decides when to reconnect.
 */
export async function watchTerminalTurns(
  onFrame: (frame: Record<string, any>) => void,
  signal: AbortSignal,
): Promise<void> {
  const open = () => apiFetch('/api/chat/watch', {
    method: 'GET',
    headers: { Accept: 'text/event-stream' },
    credentials: 'include',
    signal,
  })
  // The watch outlives the access token: an hour after sign-in its reconnect
  // carries an expired one. Refresh the session once, as every other request
  // does, and never send a background stream to the sign-in page.
  let response = await open()
  if (response.status === 401 && await refreshAuthTokens('shopper').catch(() => false)) {
    response = await open()
  }
  if (!response.ok) throw await errorFromResponse(response)
  const reader = response.body?.getReader()
  if (!reader) {
    throw new ChatServiceError('The response did not include a stream.', {
      code: 'stream_interrupted',
    })
  }
  const decoder = new TextDecoder()
  const processLine = (line: string) => {
    if (!line.startsWith('data:')) return
    let frame: Record<string, any>
    try {
      frame = JSON.parse(line.slice(5).trimStart())
    } catch {
      return
    }
    onFrame(frame)
  }
  let buffer = ''
  while (true) {
    const { done, value } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop() || ''
    lines.forEach(processLine)
  }
  buffer += decoder.decode()
  if (buffer.trim()) processLine(buffer)
}
