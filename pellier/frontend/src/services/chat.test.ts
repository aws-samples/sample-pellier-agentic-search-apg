import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

describe('chat service auth transport', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    vi.resetModules()
    localStorage.clear()
    fetchMock = vi.fn()
    global.fetch = fetchMock as unknown as typeof fetch
  })

  afterEach(() => {
    vi.restoreAllMocks()
    localStorage.clear()
  })

  it('includes cookies on streaming chat requests', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        'data: {"type":"complete","response":{"response":"done","products":[],"suggestions":[]}}\n\n',
        { status: 200 },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')
    const updates: unknown[] = []

    const result = await sendChatMessageStreaming(
      'hello',
      [],
      (event) => updates.push(event),
    )

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const [, init] = fetchMock.mock.calls[0]
    expect(init).toMatchObject({
      method: 'POST',
      credentials: 'include',
      headers: expect.objectContaining({ Accept: 'text/event-stream' }),
    })
    expect(JSON.parse(init.body as string)).not.toHaveProperty('response_mode')
    expect(updates).toHaveLength(1)
    expect(result.response).toBe('done')
  })

  it('refreshes the shopper session once and replays a 401 typed chat POST', async () => {
    fetchMock
      .mockResolvedValueOnce(new Response('{}', { status: 401 }))
      .mockResolvedValueOnce(new Response('{}', { status: 200 }))
      .mockResolvedValueOnce(
        new Response(
          'data: {"type":"complete","response":{"response":"done","products":[]}}\n\n',
          { status: 200 },
        ),
      )

    const { sendChatMessageStreaming } = await import('./chat')
    const result = await sendChatMessageStreaming('hello', [], vi.fn())

    const urls = fetchMock.mock.calls.map(call => String(call[0]))
    expect(urls[1]).toContain('/api/auth/refresh?surface=shopper')
    expect(urls[2]).toContain('/api/chat/stream')
    expect(result.response).toBe('done')
  })

  it('sends the POST once when the session cannot be refreshed', async () => {
    fetchMock
      .mockResolvedValueOnce(new Response('{}', { status: 401 }))
      .mockResolvedValueOnce(new Response('{}', { status: 401 }))

    const { sendChatMessageStreaming } = await import('./chat')
    await expect(sendChatMessageStreaming('hello', [], vi.fn())).rejects.toBeDefined()

    const urls = fetchMock.mock.calls.map(call => String(call[0]))
    expect(urls.filter(url => url.includes('/api/chat/stream'))).toHaveLength(1)
    expect(urls).toHaveLength(2)
  })

  it('sends the selected live agent configuration', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        'data: {"type":"complete","response":{"response":"done","products":[]}}\n\n',
        { status: 200 },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')
    await sendChatMessageStreaming(
      'find a gift',
      [],
      vi.fn(),
      undefined,
      true,
      'CUST-ANNA',
    )

    const [, init] = fetchMock.mock.calls[0]
    const body = JSON.parse(init.body as string)
    expect(body).toMatchObject({
      guardrails_enabled: true,
      customer_id: 'CUST-ANNA',
    })
    expect(body).not.toHaveProperty('pattern')
  })

  it('keeps prior rendered product identity in multi-turn requests', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        'data: {"type":"complete","response":{"response":"done","products":[]}}\n\n',
        { status: 200 },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')
    await sendChatMessageStreaming(
      'Keep that pair and confirm the total.',
      [
        {
          role: 'assistant',
          content: 'The Beeswax Pillar Candle and Brass Incense Holder make a quiet ritual.',
          timestamp: new Date(),
          products: [
            {
              id: 41,
              name: 'Beeswax Pillar Candle',
              price: 38,
              image: '',
              category: 'Home',
            },
            {
              id: 42,
              name: 'Brass Incense Holder',
              price: 45,
              image: '',
              category: 'Home',
            },
            {
              id: 43,
              name: 'Ceramic Ring Dish',
              price: 35,
              image: '',
              category: 'Home',
            },
          ],
        },
      ],
      vi.fn(),
    )

    const [, init] = fetchMock.mock.calls[0]
    expect(JSON.parse(init.body as string).conversation_history).toEqual([
      {
        role: 'assistant',
        content: 'The Beeswax Pillar Candle and Brass Incense Holder make a quiet ritual.',
        products: [
          {
            id: 41,
            name: 'Beeswax Pillar Candle',
            price: 38,
            category: 'Home',
          },
          {
            id: 42,
            name: 'Brass Incense Holder',
            price: 45,
            category: 'Home',
          },
        ],
      },
    ])
  })

  it('sends zero, two, then four prior messages across a three-turn thread', async () => {
    fetchMock.mockImplementation(
      async () =>
        new Response(
          'data: {"type":"complete","response":{"response":"done","products":[]}}\n\n',
          { status: 200 },
        ),
    )

    const { sendChatMessageStreaming } = await import('./chat')
    const turn1User = {
      role: 'user' as const,
      content: 'Something for a slower morning routine',
      timestamp: new Date(),
    }
    const turn1Assistant = {
      role: 'assistant' as const,
      content: 'The Stoneware Pour-Over Set establishes the ritual.',
      timestamp: new Date(),
    }
    const turn2User = {
      role: 'user' as const,
      content: 'What goes well with the pour-over set, keeping to the same materials and morning routine?',
      timestamp: new Date(),
    }
    const turn2Assistant = {
      role: 'assistant' as const,
      content: 'The Ceramic Tumblers and Jute Placemats, Set of 4 are the strongest companions.',
      timestamp: new Date(),
    }

    await sendChatMessageStreaming(turn1User.content, [], vi.fn())
    await sendChatMessageStreaming(
      turn2User.content,
      [turn1User, turn1Assistant],
      vi.fn(),
    )
    await sendChatMessageStreaming(
      'Without asking me to repeat the ritual or material, which pairing should I choose and why?',
      [turn1User, turn1Assistant, turn2User, turn2Assistant],
      vi.fn(),
    )

    expect(
      fetchMock.mock.calls.map(([, init]) =>
        JSON.parse(init.body as string).conversation_history,
      ),
    ).toEqual([
      [],
      [
        { role: 'user', content: turn1User.content, products: [] },
        { role: 'assistant', content: turn1Assistant.content, products: [] },
      ],
      [
        { role: 'user', content: turn1User.content, products: [] },
        { role: 'assistant', content: turn1Assistant.content, products: [] },
        { role: 'user', content: turn2User.content, products: [] },
        { role: 'assistant', content: turn2Assistant.content, products: [] },
      ],
    ])
  })

  it('classifies non-2xx responses using status and response detail', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Chat service not initialized' }), {
        status: 503,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      name: 'ChatServiceError',
      code: 'service_unavailable',
      status: 503,
      retryable: true,
    })
  })

  it('does not blame the shopper for a missing route', async () => {
    // A 404 means the endpoint is not there — a wrong backend target or a dev
    // proxy pointed at the other branch's port. Classing it as a request
    // validation failure told the shopper to reword a perfectly good question,
    // so it must degrade as service availability and stay retryable.
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'Not Found' }), {
        status: 404,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('Is the Hadley shirt at the Brooklyn warehouse?', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'service_unavailable',
      status: 404,
      retryable: true,
    })
  })

  it('still classifies real request validation as invalid_request', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: 'customer_id failed pattern check' }), {
        status: 422,
        headers: { 'Content-Type': 'application/json' },
      }),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'invalid_request',
      status: 422,
    })
  })

  it('does not misclassify a bare 401 as a policy denial', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ detail: 'HTTP 401 Unauthorized: invalid bearer token' }),
        { status: 401, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'authentication_required',
      retryable: false,
    })
  })

  it('does not turn an infrastructure AccessDeniedException into a policy verdict', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: 'AccessDeniedException while invoking the configured model',
        }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'service_unavailable',
      status: 503,
    })
  })

  it('treats an unstructured HTTP 403 as a retryable refusal, not a lapsed sign-in', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        JSON.stringify({ detail: 'not authorized' }),
        { status: 403, headers: { 'Content-Type': 'application/json' } },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'access_not_permitted',
      status: 403,
      retryable: true,
    })
  })

  it('rejects structured error events instead of returning fallback content', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(
        [
          'data: {"type":"content_delta","delta":"Starting..."}',
          'data: {"type":"error","code":"policy_denied","message":"Request blocked by the active policy.","retryable":false}',
          '',
        ].join('\n\n'),
        { status: 200 },
      ),
    )

    const { sendChatMessageStreaming } = await import('./chat')
    const updates: unknown[] = []

    await expect(
      sendChatMessageStreaming('process this return', [], event => updates.push(event)),
    ).rejects.toMatchObject({
      code: 'policy_denied',
      retryable: false,
    })
    expect(updates).toHaveLength(2)
  })

  it('rejects a stream that closes before a complete event', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response('data: {"type":"content_delta","delta":"Partial answer"}\n\n', {
        status: 200,
      }),
    )

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'stream_interrupted',
      retryable: true,
    })
  })

  it('normalizes fetch failures as retryable network errors', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'))

    const { sendChatMessageStreaming } = await import('./chat')

    await expect(
      sendChatMessageStreaming('hello', [], vi.fn()),
    ).rejects.toMatchObject({
      code: 'network_error',
      retryable: true,
    })
  })
})

describe('watching turns sent from the terminal', () => {
  let fetchMock: ReturnType<typeof vi.fn>

  beforeEach(() => {
    vi.resetModules()
    fetchMock = vi.fn()
    global.fetch = fetchMock as unknown as typeof fetch
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  const path = (call: unknown[]) => String(call[0])

  it('refreshes an expired session once and opens the watch again', async () => {
    fetchMock
      .mockResolvedValueOnce(new Response('{"detail":"expired"}', { status: 401 }))
      .mockResolvedValueOnce(new Response('{}', { status: 200 }))
      .mockResolvedValueOnce(new Response('data: {"type":"relay_turn","turn_id":"turn-1"}\n\n', { status: 200 }))

    const { watchTerminalTurns } = await import('./chat')
    const frames: Record<string, unknown>[] = []
    await watchTerminalTurns(frame => frames.push(frame), new AbortController().signal)

    expect(fetchMock.mock.calls.map(path)).toEqual([
      expect.stringContaining('/api/chat/watch'),
      expect.stringContaining('/api/auth/refresh?surface=shopper'),
      expect.stringContaining('/api/chat/watch'),
    ])
    expect(frames).toEqual([{ type: 'relay_turn', turn_id: 'turn-1' }])
  })

  it('stops after a refused refresh, without signing the shopper out', async () => {
    fetchMock
      .mockResolvedValueOnce(new Response('{"detail":"expired"}', { status: 401 }))
      .mockResolvedValueOnce(new Response('{}', { status: 401 }))
    const before = window.location.href

    const { watchTerminalTurns } = await import('./chat')
    await expect(watchTerminalTurns(vi.fn(), new AbortController().signal)).rejects.toBeTruthy()

    expect(fetchMock).toHaveBeenCalledTimes(2)
    expect(window.location.href).toBe(before)
  })

  describe('history the backend accepts', () => {
    const thread = (count: number) =>
      Array.from({ length: count }, (_, index) => ({
        role: index % 2 === 0 ? ('user' as const) : ('assistant' as const),
        content: `entry ${index}`,
        timestamp: new Date(0),
      }))

    const sentHistory = async (history: ReturnType<typeof thread>) => {
      fetchMock.mockResolvedValueOnce(
        new Response(
          'data: {"type":"complete","response":{"response":"ok","products":[]}}\n\n',
          { status: 200 },
        ),
      )
      const { sendChatMessageStreaming } = await import('./chat')
      await sendChatMessageStreaming('next', history, vi.fn())
      const [, init] = fetchMock.mock.calls[0]
      return JSON.parse(init.body as string).conversation_history as { content: string }[]
    }

    it.each([[49, 49], [50, 50], [51, 50]])(
      'sends %i entries as %i, newest last',
      async (count, expected) => {
        const sent = await sentHistory(thread(count))
        expect(sent).toHaveLength(expected)
        expect(sent.at(-1)?.content).toBe(`entry ${count - 1}`)
        expect(sent[0].content).toBe(`entry ${count - expected}`)
      },
    )

    it('cuts one over-long entry to the backend per-message limit', async () => {
      const long = { ...thread(1)[0], content: 'x'.repeat(8001) }
      const sent = await sentHistory([long])
      expect(sent[0].content).toHaveLength(8000)
    })

    it('never cuts an emoji in half at the limit', async () => {
      const long = { ...thread(1)[0], content: `${'x'.repeat(7999)}\u{1F600}tail` }
      const sent = await sentHistory([long])
      const content = sent[0].content
      expect(content).toBe('x'.repeat(7999))
    })
  })
})
