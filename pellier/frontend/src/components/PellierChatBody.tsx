/**
 * PellierChatBody: message rendering for the storefront chat.
 *
 * Body-only component: renders user bubbles and agent turns. No header, no
 * footer, no input; those live in ChatDrawer. An agent turn is the "show the
 * work" layout: one status line with the pulsing copper dot, the compact
 * step list with its findings, the answer settling in character by
 * character, then the product cards after the sentence that names them.
 * With the Builder view on, each step adds its layer tags and evidence. A
 * search's "How it ranked" table sits on the page above the results; here it
 * is one line that scrolls to it, so the table is never shown twice.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { motion, AnimatePresence, useReducedMotion } from 'motion/react'
import { Terminal } from 'lucide-react'
import { Link } from 'react-router-dom'
import type { AgentChatMessage } from '../hooks/useAgentChat'
import type { CartItemOrigin } from '../contexts/CartContext'
import ProductArtifactCard from './ProductArtifactCard'
import PairCard, { pairOf } from './PairCard'
import StylistHandoffCard from './StylistHandoffCard'
import ChatFailureCard, { type ReauthState } from './ChatFailureCard'
import { useTourChapter } from './tourChapters'
import {
  LayerTag,
  RankingSummary,
  RevealedProse,
  StatusLine,
  StepList,
  TurnIdLine,
  parseProse,
  principalLine,
  sentenceEndAfter,
  type RankingPayload,
} from './turn'
import { PAGE_RANKING_ID, useStoreResults } from '../contexts/StoreResultsContext'
import { catalogTurnFollowUps } from '../utils/catalogFollowUps'
import { productsNamedInAnswer } from '../utils/answerCards'
import { nextJourneyPrompt } from '../data/workshopJourneys'
import '../styles/pellier-chat.css'
import '../styles/pellier-welcome.css'
import '../styles/turn.css'
import { PellierMark } from './Wordmark'

// ---------------------------------------------------------------------------
// Props
// ---------------------------------------------------------------------------

interface PellierChatBodyProps {
  messages: AgentChatMessage[]
  sendMessage: (text?: string) => Promise<void>
  retryMessage: (text: string) => Promise<void>
  onEditRequest: (text: string) => void
  onAuthenticate: (query: string) => void
  reauth?: ReauthState
  addToCart: (item: {
    productId: number
    name: string
    price: number
    image?: string
    origin: CartItemOrigin
  }) => void
  /** Add several pieces at once: the pair card's "Add both". */
  addAllToCart?: (
    products: Array<{ productId: number; name: string; price: number; image?: string }>,
    origin: CartItemOrigin,
  ) => void
  /** Ids already in the bag. */
  bagIds?: ReadonlySet<number>
  /** Show layer tags, evidence lines and the ranking panel on each step. */
  builderView?: boolean
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function relativeTime(ts: Date): string {
  const diff = Date.now() - ts.getTime()
  if (diff < 60_000) return 'just now'
  const mins = Math.floor(diff / 60_000)
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.floor(mins / 60)
  return `${hrs}h ago`
}

/**
 * Follow-up chips for one answered turn. The scripted next turn leads when
 * there is one; catalog actions fill the remaining slots. Capped at three.
 */
const MAX_FOLLOWUPS = 3

/** The answer as a screen reader should hear it: no markdown marks. */
function plainAnswer(content: string): string {
  return parseProse(content)
    .map((block) => block.runs.map((run) => run.text).join(''))
    .join(' ')
}

/**
 * Short by design: a turn shows its latest four steps, and any earlier ones
 * wait behind "Show N earlier steps". Every tool use keeps its own step.
 */
const VISIBLE_STEPS = 4

function followupsForMessage(message: AgentChatMessage, precedingUserQuery: string | undefined): string[] {
  const catalog = catalogTurnFollowUps(
    (message.products ?? []).filter((product) => product.ownership !== 'owned'),
    [],
  )
  const scripted = nextJourneyPrompt(precedingUserQuery)
  if (!scripted) return catalog.slice(0, MAX_FOLLOWUPS)
  return [scripted, ...catalog.filter((chip) => chip !== scripted)].slice(0, MAX_FOLLOWUPS)
}

/** For each message, the content of the nearest user message before it, found in one pass. */
function questionBeforeEachMessage(messages: AgentChatMessage[]): (string | undefined)[] {
  let latestQuestion: string | undefined
  return messages.map((message) => {
    const question = latestQuestion
    if (message.role === 'user') latestQuestion = message.content
    return question
  })
}

// ---------------------------------------------------------------------------
// Body component
// ---------------------------------------------------------------------------

export default function PellierChatBody({
  messages,
  sendMessage,
  retryMessage,
  onEditRequest,
  onAuthenticate,
  reauth,
  addToCart,
  builderView = false,
  addAllToCart,
  bagIds,
}: PellierChatBodyProps) {
  const reducedMotion = useReducedMotion()
  useClockTick()
  const precedingUserQueries = useMemo(() => questionBeforeEachMessage(messages), [messages])
  // The greeting before the first question is the welcome card's job; once the
  // shopper has asked, the conversation opens on the question.
  const firstUserIndex = messages.findIndex((message) => message.role === 'user')
  const lastAssistantIndex = (() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === 'assistant') return i
    }
    return -1
  })()

  return (
    <>
      <AnimatePresence initial={false}>
        {messages.map((message, index) => index < firstUserIndex ? null : (
          <motion.div
            key={`msg-${index}-${message.timestamp.getTime()}`}
            initial={reducedMotion ? false : { opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            transition={reducedMotion ? { duration: 0 } : { duration: 0.25, ease: 'easeOut' }}
          >
            {message.role === 'user' ? (
              <UserMessage message={message} />
            ) : (
              <AgentMessage
                message={message}
                addToCart={addToCart}
                addAllToCart={addAllToCart}
                bagIds={bagIds}
                builderView={builderView}
                isLastAssistantMessage={index === lastAssistantIndex}
                precedingUserQuery={precedingUserQueries[index]}
                onFollowUp={(text) => void sendMessage(text)}
                onRetry={(text) => void retryMessage(text)}
                onEditRequest={onEditRequest}
                onAuthenticate={onAuthenticate}
                reauth={reauth}
              />
            )}
          </motion.div>
        ))}
      </AnimatePresence>
    </>
  )
}

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

/** One timer for the whole panel: re-renders it each half minute so "2m ago" keeps counting in an idle panel. */
function useClockTick(): void {
  const [, setTick] = useState(0)
  useEffect(() => {
    const id = window.setInterval(() => setTick(n => n + 1), 30_000)
    return () => window.clearInterval(id)
  }, [])
}

function UserMessage({ message }: { message: AgentChatMessage }) {
  const fromTerminal = message.source === 'terminal'
  return (
    <div className={fromTerminal ? 'ec-msg-user ec-msg-user--terminal' : 'ec-msg-user'}>
      <div className="ec-msg-user-eyebrow">
        {fromTerminal ? (
          <Terminal className="ec-msg-user-terminal" size={12} strokeWidth={2} aria-hidden="true" />
        ) : (
          <span className="ec-msg-user-dot" aria-hidden="true" />
        )}
        {fromTerminal ? 'Sent from the terminal' : 'You'}, {relativeTime(message.timestamp)}
      </div>
      <div className="ec-msg-user-text">{message.content}</div>
    </div>
  )
}

interface AgentMessageProps {
  message: AgentChatMessage
  addToCart: PellierChatBodyProps['addToCart']
  addAllToCart?: PellierChatBodyProps['addAllToCart']
  bagIds?: ReadonlySet<number>
  builderView: boolean
  onFollowUp: (text: string) => void
  onRetry: (text: string) => void
  onEditRequest: (text: string) => void
  onAuthenticate: (query: string) => void
  reauth?: ReauthState
  isLastAssistantMessage: boolean
  /** The question this answer replies to, used to find the next scripted turn. */
  precedingUserQuery: string | undefined
}

function AgentMessage({
  message,
  addToCart,
  addAllToCart,
  bagIds,
  builderView,
  onFollowUp,
  onRetry,
  onEditRequest,
  onAuthenticate,
  reauth,
  isLastAssistantMessage,
  precedingUserQuery,
}: AgentMessageProps) {
  const reducedMotion = useReducedMotion()
  const storeResults = useStoreResults()
  const pageRanking = storeResults?.pageRanking ?? null
  const pageCards = storeResults?.cards?.status === 'ready' ? storeResults.cards.products : null
  const renderRanking = useCallback(
    (ranking: RankingPayload) => (
      <RankingSummary ranking={ranking} onPageId={ranking === pageRanking ? PAGE_RANKING_ID : null} />
    ),
    [pageRanking],
  )
  const streamDone = message.agentStatus === 'complete' || message.agentStatus === undefined
  const hasTurn = Boolean(message.status) || (message.steps?.length ?? 0) > 0
  // Only a turn opened in this session reveals; history shows at once.
  const instant = !message.live
  const [reveal, setReveal] = useState(() => ({
    length: instant ? message.content.length : 0,
    finished: instant,
  }))
  const onProgress = useCallback((length: number, finished: boolean) => {
    setReveal((current) =>
      current.length === length && current.finished === finished ? current : { length, finished },
    )
  }, [])
  const revealFinished = streamDone && reveal.finished
  const steps = message.steps ?? []
  // The tour's answer chapter rings the Identity line and the folded steps, so
  // it waits for the Builder view and for the latest answer to settle. Only a
  // turn that ran in this page carries its principal: a restored one does not.
  useTourChapter(
    'answer',
    isLastAssistantMessage && builderView && Boolean(message.principal)
      && revealFinished && !message.failure && steps.length > 0,
  )

  const orderedProducts = message.products ? productsNamedInAnswer(message.products, message.content) : []
  const recommendedProducts = orderedProducts.filter((product) => product.ownership !== 'owned')
  const ownedProducts = orderedProducts.filter((product) => product.ownership === 'owned')
  // Names and prices are emphasized as rendering over the revealed text. The
  // reveal paces the raw answer, so cards landing mid-reveal never rewind it.
  // Keyed on the names themselves, so a re-sorted list with the same names
  // keeps the same ranges.
  const emphasisKey = orderedProducts.map((product) => product.name).filter(Boolean).join('\u0000')
  const emphasis = useMemo(() => (emphasisKey ? emphasisKey.split('\u0000') : []), [emphasisKey])
  // A card appears once the sentence that names it has been revealed.
  const onPage = useMemo(() => new Set((pageCards ?? []).map((card) => String(card.id))), [pageCards])
  // The page's grid already shows the pieces it holds: the dock keeps only the
  // cards the page does not, so the answer is not told twice.
  const visibleProducts = recommendedProducts.filter((product) => {
    if (onPage.has(String(product.id))) return false
    if (revealFinished) return true
    const end = sentenceEndAfter(message.content, product.name)
    return end >= 0 && reveal.length >= end
  })
  const pair = revealFinished && isLastAssistantMessage && !message.creditRequestPending && addAllToCart
    ? pairOf(recommendedProducts)
    : null

  // Once the answer has settled it leads and the steps fold beneath it; while
  // the turn runs the steps lead, since they are all there is to read.
  const answerFirst = revealFinished && !message.failure && steps.length > 0
  const turnIdLine = builderView && message.turnId && (revealFinished || message.failure)
    ? <TurnIdLine turnId={message.turnId} />
    : null
  const stepList = steps.length > 0 ? (
    <StepList
      steps={steps}
      live={!streamDone}
      builderView={builderView}
      folded={revealFinished && !message.failure}
      renderRanking={renderRanking}
      latest={VISIBLE_STEPS}
      footer={turnIdLine}
    />
  ) : null

  const statusState = message.failure ? 'failed' : message.status?.state ?? 'working'
  const statusLabel = message.failure
    ? 'Stopped before an answer'
    : message.status?.label ?? 'Sending your request'

  return (
    <div className="ec-msg-agent">
      {/* The answer is announced once, whole, when it has finished revealing.
          The status line below speaks the steps as they change; neither the
          per-character reveal nor a history load is announced. */}
      {message.live ? (
        <div className="gov-visually-hidden" role="status" aria-live="polite" aria-atomic="true">
          {revealFinished && !message.failure ? plainAnswer(message.content) : ''}
        </div>
      ) : null}
      <div className="ec-msg-agent-eyebrow">
        <PellierMark size={18} />
        Pellier
      </div>

      {/* Builder view: who the server verified for this turn, from the signed
          token. The shopper chosen on screen never decides this line. */}
      {builderView && message.principal ? (
        <p className="tn-principal" data-testid="turn-principal">
          <LayerTag>Identity</LayerTag>
          <span className="tn-principal-text">{principalLine(message.principal)}</span>
        </p>
      ) : null}

      {/* Status and steps, from real stream events. The pulse stops when the
          turn completes or fails; the list folds once the answer has settled. */}
      {hasTurn && !revealFinished && <StatusLine label={statusLabel} state={statusState} />}
      {!answerFirst ? stepList : null}

      {message.failure && (
        <ChatFailureCard
          failure={message.failure}
          onRetry={onRetry}
          onEditRequest={onEditRequest}
          onAuthenticate={onAuthenticate}
          reauth={reauth}
        />
      )}

      {message.content && (
        <div className="ec-msg-body">
          <RevealedProse
            text={message.content}
            done={streamDone}
            instant={instant}
            flush={message.stopped}
            emphasis={emphasis}
            onProgress={onProgress}
          />
        </div>
      )}

      {/* Stylist handoff card: the answer is the handoff, so no product grid. */}
      {message.escalation && revealFinished && (
        <StylistHandoffCard handoff={message.escalation} requestOpened={Boolean(message.creditRequestPending)} />
      )}

      {/* Requested, not carried out. The backend supplies the wording so no
          paraphrase can lose the guarantee. */}
      {message.creditRequestPending && revealFinished && (
        <div className="ec-credit-request-pending" data-testid="pellier-credit-request-pending" role="status">
          <p>{message.creditRequestPending.message}</p>
          {message.creditRequestPending.customerId ? (
            <Link to={`/operator/clients/${encodeURIComponent(message.creditRequestPending.customerId)}`}>
              Open the request in Operator
            </Link>
          ) : null}
        </div>
      )}

      {visibleProducts.length > 0 && !message.creditRequestPending && (
        <div className="ec-artifacts" data-settled={revealFinished}>
          {visibleProducts.map((product, pIdx) => (
            <motion.div
              key={product.id || pIdx}
              initial={reducedMotion ? false : { opacity: 0, y: 8 }}
              animate={{ opacity: 1, y: 0 }}
              transition={reducedMotion ? { duration: 0 } : { duration: 0.34, ease: 'easeOut' }}
            >
              <ProductArtifactCard
                product={product}
                rankIndex={pIdx}
                onPrompt={(prompt) => onFollowUp(prompt)}
                onAddToCart={() => {
                  addToCart({
                    productId: product.id,
                    name: product.name,
                    price: product.price,
                    image: product.image || '',
                    origin: 'chat',
                  })
                }}
              />
            </motion.div>
          ))}
        </div>
      )}

      {ownedProducts.length > 0 && revealFinished && !message.creditRequestPending && (
        <section className="ec-owned-artifacts" aria-labelledby="collection-pieces-heading">
          <div id="collection-pieces-heading" className="ec-owned-artifacts-label">
            Already in your collection
          </div>
          <div className="ec-artifacts" data-settled="true">
            {ownedProducts.map((product, pIdx) => (
              <motion.div
                key={product.id || pIdx}
                initial={reducedMotion ? false : { opacity: 0, y: 8 }}
                animate={{ opacity: 1, y: 0 }}
                transition={reducedMotion ? { duration: 0 } : { duration: 0.34, ease: 'easeOut' }}
              >
                <ProductArtifactCard product={product} rankIndex={pIdx} onPrompt={(prompt) => onFollowUp(prompt)} />
              </motion.div>
            ))}
          </div>
        </section>
      )}

      {pair && addAllToCart ? (
        <PairCard
          pair={pair}
          inBag={bagIds ?? new Set<number>()}
          onAddBoth={(items) =>
            addAllToCart(
              items.map((product) => ({
                productId: product.id,
                name: product.name,
                price: product.price,
                image: product.image || '',
              })),
              'search-quick-add',
            )
          }
        />
      ) : null}

      {answerFirst ? stepList : null}

      {/* Builder view: the id that joins this answer to its tool_audit rows and
          its spans in CloudWatch. Shown once the turn settles, so it never
          moves the answer while it reveals. */}
      {answerFirst ? null : turnIdLine}

      {revealFinished && isLastAssistantMessage && !message.failure && (
        <div className="ec-followups">
          {followupsForMessage(message, precedingUserQuery).map((chip) => (
            <button key={chip} type="button" className="ec-followup" onClick={() => onFollowUp(chip)}>
              {chip}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
