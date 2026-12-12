import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'

import StepList, { HIDE_EARLIER, earlierSummary, failedSuffix, foldSummary } from './StepList'
import { SHOW_RAW_STEP } from './StepFacts'
import { evidenceLine } from './evidence'
import type { TurnStep } from './turnTypes'

const ROUTE: TurnStep = {
  id: 'route',
  label: 'Understanding your request',
  status: 'done',
  finding: 'Sent to the Catalog agent: gift',
  tags: ['Router', 'Skills'],
  builder: {
    tool: null,
    intent: 'catalog',
    agent: 'Catalog agent',
    model_id: 'global.anthropic.claude-opus-5-5',
    skills: [{ name: 'gifts', display_name: 'The Gift Table', path: 'skills/gifts/SKILL.md', loaded: 'fixed' }],
    skill_mode: 'fixed',
  },
}

const SEARCH: TurnStep = {
  id: 'step-1',
  label: 'Searching the catalog in Aurora',
  status: 'done',
  finding: '9 under $100 and in stock, candles left out',
  tags: ['Aurora'],
  builder: {
    tool: 'search_products',
    rail: 'in-process',
    duration_ms: 184,
    audit_id: 9031,
    receipt_id: 412,
    ranking: {
      available: true,
      rrf_k: 60,
      arms: { full_text: 12, vector: 20, fused: 23 },
      filters: { kept: 23, of: 100, removed: { budget: 61, stock: 9, exclusions: 4 } },
      rows: [
        { product_id: '65', name: 'Stoneware Mugs, Set of 2', fts_rank: 2, vec_rank: 1, similarity: 0.61, rrf_score: 0.0325, rerank_score: 0.84, before: 1, after: 1, moved: 0 },
      ],
    },
  },
}

const TICKETS: TurnStep = {
  id: 'step-2',
  label: 'Reading your tickets',
  status: 'done',
  finding: '1 open ticket, 1 closed',
  tags: ['Aurora', 'Identity'],
  builder: {
    tool: 'get_tickets',
    rail: 'in-process',
    audit_id: 9032,
    identity: { binding: 'overwritten', requested_customer: 'CUST-JESSICA', bound_customer: 'CUST-THEO', authorized_customer: 'CUST-THEO' },
  },
}

const RUNNING: TurnStep = { id: 'step-3', label: 'Checking stock in three warehouses', status: 'running', tags: ['Aurora'] }

/** A step's evidence rows as { label: value text }. */
function factRows(list: HTMLElement): Record<string, string> {
  return Object.fromEntries(
    Array.from(list.querySelectorAll('.tn-fact')).map(row => [
      row.querySelector('dt')?.textContent ?? '',
      row.querySelector('dd')?.textContent ?? '',
    ]),
  )
}

describe('StepList', () => {
  it('shows each step with its finding and keeps tool names and ids out of the shopper view', () => {
    render(<StepList steps={[ROUTE, SEARCH, RUNNING]} live builderView={false} />)
    const list = screen.getByTestId('turn-steps')
    expect(within(list).getAllByTestId('turn-step')).toHaveLength(3)
    expect(screen.getByText('9 under $100 and in stock, candles left out')).toBeInTheDocument()
    expect(screen.getByText('in progress')).toBeInTheDocument()
    expect(list.textContent).not.toContain('search_products')
    expect(list.textContent).not.toContain('CUST-')
    expect(screen.queryByTestId('layer-tag')).toBeNull()
    expect(screen.queryByTestId('ranking-panel')).toBeNull()
  })

  it('folds to one line after the answer and expands on request', async () => {
    const user = userEvent.setup()
    render(<StepList steps={[ROUTE, SEARCH, TICKETS]} live={false} builderView={false} folded />)
    const fold = screen.getByTestId('turn-fold')
    expect(fold).toHaveTextContent('How Pellier answered, 3 steps')
    expect(fold).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('turn-steps')).toBeNull()
    await user.click(fold)
    expect(fold).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('turn-steps')).toBeInTheDocument()
    expect(foldSummary(1)).toBe('How Pellier answered, 1 step')
  })

  describe('the Router finding on the folded turn', () => {
    it('stays visible on the closed fold with the Builder view on, word for word', async () => {
      const user = userEvent.setup()
      render(<StepList steps={[ROUTE, SEARCH]} live={false} builderView folded />)
      expect(screen.getByTestId('turn-fold-route')).toHaveTextContent('Router')
      expect(screen.getByTestId('turn-fold-route')).toHaveTextContent('Sent to the Catalog agent: gift')
      // Open, the step list carries it, so the line is not said twice.
      await user.click(screen.getByTestId('turn-fold'))
      expect(screen.queryByTestId('turn-fold-route')).toBeNull()
      expect(screen.getAllByText('Sent to the Catalog agent: gift')).toHaveLength(1)
    })

    it('is hidden with the Builder view off', () => {
      render(<StepList steps={[ROUTE, SEARCH]} live={false} builderView={false} folded />)
      expect(screen.queryByTestId('turn-fold-route')).toBeNull()
      expect(document.body.textContent).not.toContain('Sent to the')
    })

    it('shows the default-route text as the step gave it', () => {
      const fallback = { ...ROUTE, finding: 'Sent to the Catalog agent (default)' }
      render(<StepList steps={[fallback]} live={false} builderView folded />)
      expect(screen.getByTestId('turn-fold-route')).toHaveTextContent('Sent to the Catalog agent (default)')
    })

    it('shows nothing invented when the turn has no Router finding', () => {
      render(<StepList steps={[{ ...ROUTE, finding: undefined }, SEARCH]} live={false} builderView folded />)
      expect(screen.queryByTestId('turn-fold-route')).toBeNull()
    })
  })

  it('draws the footer, such as the turn id, only inside the open fold', async () => {
    const user = userEvent.setup()
    render(<StepList steps={[ROUTE]} live={false} builderView={false} folded footer={<span data-testid="foot">turn-1</span>} />)
    expect(screen.queryByTestId('foot')).toBeNull()
    await user.click(screen.getByTestId('turn-fold'))
    expect(screen.getByTestId('foot')).toBeInTheDocument()
  })

  it('does not fold failed steps behind a check', async () => {
    // Two failed tool calls in a four-step turn: the folded line says so, with the alert icon.
    const unknownTool: TurnStep = { id: 'step-2', label: 'Checking stock in three warehouses', status: 'failed', finding: 'Unknown tool: check_stock', tags: ['Aurora'] }
    const throttled: TurnStep = { id: 'step-3', label: 'Reading your orders', status: 'failed', finding: 'Gateway unavailable', tags: ['Aurora'] }
    render(<StepList steps={[ROUTE, SEARCH, unknownTool, throttled]} live={false} builderView folded />)
    const fold = screen.getByTestId('turn-fold')
    expect(fold).toHaveTextContent('How Pellier answered, 4 steps, 2 did not complete')
    expect(fold).toHaveAttribute('data-status', 'failed')
    expect(fold.querySelector('.lucide-circle-alert')).not.toBeNull()
    expect(fold.querySelector('.lucide-check')).toBeNull()
  })

  it('keeps the plain check and summary when every step completed', () => {
    render(<StepList steps={[ROUTE, SEARCH]} live={false} builderView folded />)
    const fold = screen.getByTestId('turn-fold')
    expect(fold).toHaveTextContent(/^How Pellier answered, 2 steps$/)
    expect(fold).toHaveAttribute('data-status', 'done')
    expect(fold.querySelector('.lucide-check')).not.toBeNull()
    expect(failedSuffix(0)).toBe('')
    expect(failedSuffix(1)).toBe(', 1 did not complete')
  })

  it('adds layer tags, the evidence line and the ranking panel with the Builder view on', () => {
    render(<StepList steps={[ROUTE, SEARCH]} live={false} builderView />)
    const tags = screen.getAllByTestId('layer-tag').map(tag => tag.textContent)
    expect(tags).toEqual(['Router', 'Skills', 'Aurora'])
    const [router, search] = screen.getAllByTestId('turn-evidence')
    expect(factRows(router)).toEqual({
      Intent: 'catalog',
      Model: 'global.anthropic.claude-opus-5-5',
      Skills: 'gifts(carried in the prompt)',
    })
    expect(factRows(search)).toMatchObject({ 'Audit row': '9031', Receipt: '412', Rail: 'in-process', Took: '184 ms' })
    expect(screen.getByTestId('ranking-panel')).toBeInTheDocument()
  })

  it('says in plain words how each skill reached the agent', () => {
    expect(evidenceLine(ROUTE)).toContain('skills gifts (carried in the prompt)')
    const opened: TurnStep = {
      ...ROUTE,
      builder: {
        ...ROUTE.builder!,
        skills: [{ name: 'gifts', display_name: 'The Gift Table', path: 'skills/gifts/SKILL.md', loaded: 'on demand' }],
        skill_mode: 'on_demand',
      },
    }
    render(<StepList steps={[opened]} live={false} builderView />)
    expect(factRows(screen.getByTestId('turn-evidence'))).toMatchObject({ Skills: 'gifts(opened on demand)' })
    expect(evidenceLine(opened)).toContain('skills gifts (opened on demand)')
  })

  it.each([
    [1, 5, '1 fact, 5 orders from Aurora PostgreSQL'],
    [2, 1, '2 facts, 1 order from Aurora PostgreSQL'],
    [0, 0, '0 facts, 0 orders from Aurora PostgreSQL'],
  ])('counts %i customer facts and %i orders in plain English', (facts, orders, expected) => {
    const route: TurnStep = {
      ...ROUTE,
      builder: { ...ROUTE.builder!, memory: { facts, orders, source: 'Aurora PostgreSQL' } },
    }
    render(<StepList steps={[route]} live={false} builderView />)
    expect(factRows(screen.getByTestId('turn-evidence'))).toMatchObject({ 'Customer record': expected })
    expect(evidenceLine(route)).toContain(expected)
  })

  it('stacks a model id above its label so it never breaks inside the token', () => {
    const read: TurnStep = {
      id: 'get_orders', label: "Reading Jessica's orders", status: 'done', tags: ['Aurora'],
      builder: { tool: 'get_orders', model_id: 'global.anthropic.claude-sonnet-5-5', rail: 'in-process' },
    }
    render(<StepList steps={[read]} live={false} builderView />)
    const rows = Array.from(screen.getByTestId('turn-evidence').querySelectorAll('.tn-fact'))
    const stacked = Object.fromEntries(rows.map(row => [row.querySelector('dt')?.textContent, row.getAttribute('data-stacked')]))
    expect(stacked).toEqual({ Tool: null, Model: 'true', Rail: null })
  })

  it('renders the identity binding from structured fields, never from prose', () => {
    render(<StepList steps={[TICKETS]} live={false} builderView />)
    expect(factRows(screen.getByTestId('turn-evidence'))).toMatchObject({
      Identity: 'model asked for CUST-JESSICA, server bound CUST-THEO (overwritten)',
      'Audit row': '9032',
    })
  })

  it('shows the latest steps and collapses the earlier ones, never merging them', async () => {
    const user = userEvent.setup()
    const searches: TurnStep[] = [1, 2, 3, 4, 5, 6].map(index => ({
      ...SEARCH,
      id: `step-${index}`,
      finding: `${index} found under $100`,
      builder: { ...SEARCH.builder!, receipt_id: 600 + index, ranking: null },
    }))
    render(<StepList steps={[ROUTE, ...searches]} live={false} builderView latest={4} />)
    const rows = () =>
      screen.getAllByTestId('turn-step').map(row => row.querySelector('.tn-finding')?.textContent)
    expect(rows()).toEqual([3, 4, 5, 6].map(index => `${index} found under $100`))

    const earlier = screen.getByTestId('turn-earlier')
    expect(earlier).toHaveTextContent('Show 3 earlier steps')
    expect(earlier).toHaveAttribute('aria-expanded', 'false')
    expect(earlier).toHaveAttribute('aria-controls', screen.getByTestId('turn-steps').id)

    await user.click(earlier)
    expect(earlier).toHaveTextContent(HIDE_EARLIER)
    expect(earlier).toHaveAttribute('aria-expanded', 'true')
    expect(rows()).toEqual(['Sent to the Catalog agent: gift', ...searches.map(step => step.finding)])
    // Every step keeps its own evidence: six receipts, one each.
    const receipts = screen.getAllByTestId('turn-evidence').slice(1).map(line => factRows(line).Receipt)
    expect(receipts).toEqual(['601', '602', '603', '604', '605', '606'])

    await user.click(earlier)
    expect(screen.getAllByTestId('turn-step')).toHaveLength(4)
    expect(earlierSummary(1)).toBe('Show 1 earlier step')
  })

  it('shows every step with no control when the turn fits or no limit is set', () => {
    const { rerender } = render(
      <StepList steps={[ROUTE, SEARCH, TICKETS]} live={false} builderView={false} latest={4} />,
    )
    expect(screen.getAllByTestId('turn-step')).toHaveLength(3)
    expect(screen.queryByTestId('turn-earlier')).toBeNull()
    const many = [ROUTE, SEARCH, TICKETS, RUNNING, { ...RUNNING, id: 'step-4' }]
    rerender(<StepList steps={many} live builderView={false} />)
    expect(screen.getAllByTestId('turn-step')).toHaveLength(5)
    expect(screen.queryByTestId('turn-earlier')).toBeNull()
  })

  it('keeps the earlier steps collapsed inside the opened fold', async () => {
    const user = userEvent.setup()
    const many = [ROUTE, SEARCH, TICKETS, RUNNING, { ...TICKETS, id: 'step-4' }]
      .map(step => ({ ...step, status: 'done' as const }))
    render(<StepList steps={many} live={false} builderView={false} folded latest={4} />)
    expect(screen.getByTestId('turn-fold')).toHaveTextContent('How Pellier answered, 5 steps')
    expect(screen.queryByTestId('turn-earlier')).toBeNull()
    await user.click(screen.getByTestId('turn-fold'))
    expect(screen.getByTestId('turn-earlier')).toHaveTextContent('Show 1 earlier step')
    expect(screen.getAllByTestId('turn-step')).toHaveLength(4)
  })

  it('marks a failed step without a check', () => {
    render(<StepList steps={[{ ...RUNNING, status: 'failed', finding: 'The stock check did not complete' }]} live={false} builderView={false} />)
    expect(screen.getByText('did not complete')).toBeInTheDocument()
    expect(screen.getByText('The stock check did not complete')).toBeInTheDocument()
  })
})

describe('StepList evidence rows', () => {
  const GRANTED: TurnStep = {
    ...ROUTE,
    builder: {
      ...ROUTE.builder!,
      grant: { tools: ['search_products', 'check_stock'], rule: 'Every stock answer starts from check_stock' },
      remembered: { source: 'AgentCore Memory', strategy: 'USER_PREFERENCE', records: ['mem-923e37b1-4c2a'] },
    },
  }

  it('lists the tools the agent may call as chips and the memory record as an id', () => {
    render(<StepList steps={[GRANTED]} live={false} builderView />)
    const evidence = screen.getByTestId('turn-evidence')
    const row = (label: string) => within(evidence).getByText(label).closest('.tn-fact') as HTMLElement
    const chips = Array.from(row('Tool list').querySelectorAll('.tn-chip-code')).map(chip => chip.textContent)
    expect(chips).toEqual(['search_products', 'check_stock'])
    expect(row('Tool list')).toHaveTextContent('Catalog agent:')
    expect(row('Prompt rule')).toHaveTextContent('"Every stock answer starts from check_stock"')
    expect(within(row('Memory')).getByText('mem-923e37b1-4c2a').tagName).toBe('CODE')
  })

  it('keeps the whole raw line behind a disclosure', () => {
    render(<StepList steps={[GRANTED]} live={false} builderView />)
    const raw = screen.getByTestId('turn-evidence-raw')
    expect(raw).not.toHaveAttribute('open')
    expect(within(raw).getByText(SHOW_RAW_STEP)).toBeInTheDocument()
    expect(raw).toHaveTextContent('intent catalog; model global.anthropic.claude-opus-5-5; Catalog agent tool list:')
    expect(raw).toHaveTextContent('Remembered: AgentCore Memory record mem-923e37b1-4c2a (user preference)')
  })

  it('draws no evidence rows with the Builder view off', () => {
    render(<StepList steps={[GRANTED]} live={false} builderView={false} />)
    expect(screen.queryByTestId('turn-evidence')).toBeNull()
    expect(screen.queryByTestId('turn-evidence-raw')).toBeNull()
  })

  it('copies an id from its chip', async () => {
    const user = userEvent.setup()
    const writes: string[] = []
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async (text: string) => { writes.push(text) } },
      configurable: true,
    })
    render(<StepList steps={[SEARCH]} live={false} builderView />)
    await user.click(screen.getByRole('button', { name: 'Copy audit row id' }))
    expect(writes).toEqual(['9031'])
    expect(screen.getByRole('button', { name: 'Copied audit row id' })).toBeInTheDocument()
    Reflect.deleteProperty(navigator, 'clipboard')
  })
})
