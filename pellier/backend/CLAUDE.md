# Pellier backend guidance

This directory owns FastAPI, the Router and the three Strands agents, the
Operator's investigation graph, the store tools, retrieval, memory, AgentCore
adapters, policy integration, SSE streaming, and backend tests.

Read the repository `CLAUDE.md` first and choose participant or maintainer
mode before editing.

## Participant mode: governed Labs 1–4

The root guidance lists every permitted region. This module contains four:

| Task | File | Marker |
|---|---|---|
| 1A | `services/store_tools.py` | `Vector search - order by meaning` |
| 1B | `services/search_plan.py` | `Search plan - preserve requirements` |
| 2A | `agents/stock_agent.py` | `Stock agent - definition` |
| 3A | `services/agentcore_gateway.py` | `Support agent - Gateway tools` |

For SQL, Cedar and Gateway publication tasks, use the root map and the guide.
Those tasks are not forbidden because their files are outside this module.

Do not ask for a prediction. For an applied task, explain the change as soon as
asked. For a built task, name the invariant, read surrounding patterns and give
one hint at a time. Wait for their request before proposing an edit inside the
selected START-END markers. When the participant asks for the answer, the solution
or the fix, in any words, give the finished lines for that region and the check that
proves them. Do not change
signatures, decorators, imports or other regions. Never inspect `solutions/`
or `takeaway/`. Verification is the task's check command and its pass line, in the
terminal; run it when the participant asks. Never send them to the app to verify;
explain what the result establishes and what it does not. A passing
in-process check is not managed execution proof.

Model and prompt configuration are supplied in Task 2A. Do not add temperature;
the configured profile does not support that argument. Task 3B's direct
Gateway probe tests Cedar separately from the managed caller binding.

## Maintainer architecture

- `app.py` owns FastAPI startup, route registration, smoke mode, and SPA
  serving.
- `services/chat.py` owns the streamed turn contract. Preserve SSE ordering,
  terminal events, cumulative versus delta semantics, and error taxonomy.
- `services/intent_router.py` is the Router: deterministic, no model call,
  three intents.
- `agents/` owns the Catalog, Stock and Support agents and their tool grants.
- `services/store_tools.py` is the one implementation of the nine store tools;
  `services/agent_tools.py` wraps them for the local agents and owns the
  caller-bound boundaries.
- `services/operator_graph.py` is the Operator's Investigator and Advisor;
  `routes/operator.py` serves the desk. After Lab 3, `operator_runtime.py` runs
  that graph through `services/operator_gateway.py`, with the staff actor and
  case fixed before model tools are constructed. Approval and Execute stay in
  the desk; the Runtime has no database credentials or credit execution tool.
- `skills/` loads root `skills/*/SKILL.md` files into the agents' prompts.
- `agentcore_runtime.py`, `services/agentcore_*`, and `services/managed_policy.py`
  own managed-boundary behavior. Report what a managed service said; do not
  fabricate readiness.

## Backend rules

- Read `../../VOICE.md` before editing model prompts or shopper-visible copy.
- Keep centralized shopper copy in `pellier_copy.py` when practical.
- Preserve JSON/SSE machine fields while improving human-readable messages.
- Distinguish Cedar policy denial, authentication failure, service
  unavailability, and request validation failures.
- Do not call a bare 401 a Cedar DENY.
- Use parameterized SQL and explicit transactions for write paths.
- Keep ALLOW execution rows and DENY absence proof auditable.
- Do not add model parameters unsupported by the configured Bedrock profile.
- If an auto-applied backend file changes, update its solution twin and run
  `tests/test_solutions_parity.py`.

## Backend validation

From `pellier/backend`:

```bash
python -m pytest -q
python tests/test_copy_compliance.py
```

`python -m pytest -q` needs no environment setup. `tests/conftest.py` pins a
hermetic environment: it sets `PELLIER_DISABLE_DOTENV=1` so `Settings` ignores
any real `.env`, and supplies `DB_*` placeholders so importing `config` cannot
raise. Do not reintroduce a `DB_HOST=... python -m pytest` prefix, and do not
remove those lines. Without the dotenv guard, tests asserting a variable is
absent read a developer's live `.env` and fail only on boxes that have been
through bootstrap; without the placeholders, every module touching settings
reports a collection error.

Never point a test at workshop Aurora unless the test explicitly requires
live integration and the operator has approved it.
