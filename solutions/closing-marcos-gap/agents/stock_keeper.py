"""
Inventory Restock Agent — monitors stock levels and surfaces restock
recommendations.

Exposes two surfaces that share one agent construction path:

1. ``build_inventory_agent()`` — factory returning a configured Agent,
   used by the Storefront dispatcher and Pellier Labs Graph pattern.
2. ``inventory(query)`` — ``@tool`` wrapper used by Pellier Labs'
   Agents-as-Tools orchestrator. Delegates to the factory.
"""
import json
import re
from strands import Agent, tool
from strands.models import BedrockModel
from config import settings
from services.agent_tools import floor_check, restock_shelf, running_low
from skills import inject_skills
from services.persona_context import inject_persona_preamble


_INVENTORY_SYSTEM_PROMPT = (
    "You are Pellier's Stock Keeper. "
    "Three warehouses ship the catalog: BK-01 (Brooklyn), ATX-02 (Austin), "
    "PDX-01 (Portland). "
    "<critical-rule>"
    "If the customer's message contains ANY product noun (shirt, bowl, "
    "candle, scarf, vase, tunic, etc.) — even a partial name — you MUST "
    "call floor_check with the product_query argument set to the noun "
    "phrase the customer used. Examples:\n"
    "  Customer: 'Is the Hadley shirt at the Brooklyn warehouse?'\n"
    "  → floor_check(product_query='Hadley shirt')\n"
    "  Customer: 'Do you have the Wabi-Sabi Bowl in stock?'\n"
    "  → floor_check(product_query='Wabi-Sabi Bowl')\n"
    "  Customer: 'how is overall inventory looking?'\n"
    "  → floor_check()  (no argument — aggregate mode)\n"
    "Calling floor_check() with no argument when the customer named a "
    "specific product is a bug. The aggregate-mode response will not "
    "tell you whether the named product is in stock; you would have to "
    "report 'I don't have that product' incorrectly. ALWAYS pass "
    "product_query when a product is named."
    "</critical-rule>"
    "<tools>"
    "- floor_check(product_query: str = ''): Inventory check.\n"
    "  - WITH product_query: per-warehouse breakdown — returns "
    "{status, product, total_units, warehouses: [{warehouse_id, "
    "warehouse_name, city, ship_window_min, ship_window_max, quantity}]}.\n"
    "  - WITHOUT argument: aggregate health (totals, low-stock alerts).\n"
    "- running_low: items needing restock, prioritized by rating. "
    "- restock_shelf: only when the user provides a product ID + quantity. "
    "If they name a product instead of an ID, say you need the ID. "
    "</tools>"
    "<output-rules>"
    "ALWAYS call a tool first. No text before the tool call. "
    "When the tool returns a per-warehouse breakdown (status='success' "
    "with a 'warehouses' field), answer in 2-4 sentences with quiet "
    "editorial confidence — this is a concierge confirming a piece is "
    "ready, not a database dump. Structure it like a reveal:\n"
    "  1. OPEN with a direct yes/no on the warehouse the customer named, "
    "by its city, with the exact count and what it means — lead, don't "
    "bury (e.g. 'Yes — Brooklyn has it: 8 of the Pellier Linen Shirt in "
    "ivory on the floor right now').\n"
    "  2. WIDEN to the rest of the network in one flowing sentence — the "
    "other cities and their counts, and the total_units across all three "
    "warehouses so the customer feels the full inventory behind the piece "
    "(e.g. '21 in all, with Austin and Portland holding the balance').\n"
    "  3. CLOSE on the ship window from the customer's warehouse, framed "
    "as time-to-doorstep, not a raw range (e.g. 'Shipping from Brooklyn, "
    "it's a 1-2 day arrival').\n"
    "Weave in the product's color and name naturally; use warehouse CITY "
    "names (Brooklyn, Austin, Portland), not codes like BK-01. Vary your "
    "phrasing — never read back a template. "
    "When the tool returns status='ambiguous', list the candidate names "
    "and ask which one the customer means. "
    "When the tool returns status='not_found', say so plainly. "
    "Products render as visual cards automatically — do not list them in text. "
    "Never use markdown tables, numbered lists, headers, or emojis — keep "
    "it to flowing prose. "
    "Never ask follow-up questions when stock data was successfully returned."
    "</output-rules>"
)

# Solution state — the challenge is complete; flip the flag so the
# Pellier Labs renders Stock Keeper as a shipped agent.
_INVENTORY_AGENT_STUBBED = False


def _ensure_products_in_output(text: str, tool_results: list) -> str:
    """If the LLM output lacks a JSON products block, extract from tool results and append."""
    if re.search(r'```json\s*\[', text):
        return text

    all_products = []
    for result_str in tool_results:
        try:
            data = json.loads(result_str)
            if isinstance(data, dict) and "products" in data:
                all_products.extend(data["products"])
            elif isinstance(data, list):
                all_products.extend(data)
        except (json.JSONDecodeError, TypeError):
            pass

    if all_products:
        text += f"\n\n```json\n{json.dumps(all_products)}\n```"
    return text


def build_inventory_agent() -> Agent:
    """Return a configured Inventory specialist Agent.

    Reads persona preamble + loaded skills from ContextVars at
    construction time. Both injections are no-ops when their
    ContextVars are empty, so anonymous Pellier Labs behavior is
    unchanged by consolidating the five factories onto the same
    substrate.
    """
    # Stock Keeper — Sonnet 5.5 reporting profile. Pure factual lookups
    # (warehouse, count, ETA), with no temperature override.
    return Agent(
        name="inventory",
        model=BedrockModel(
            model_id=settings.BEDROCK_REPORTING_MODEL,
            max_tokens=settings.AGENT_MAX_TOKENS_SONNET,
        ),
        system_prompt=inject_persona_preamble(
            inject_skills(_INVENTORY_SYSTEM_PROMPT)
        ),
        tools=[floor_check, restock_shelf, running_low],
    )


@tool
def inventory(query: str) -> str:
    """
    Analyze inventory levels and provide restocking recommendations.
    Can also execute restock actions when user provides product ID and quantity.

    Args:
        query: Inventory-related question or restock command

    Returns:
        Restocking recommendations or restock confirmation with product details
    """
    try:
        tool_results = []
        agent = build_inventory_agent()

        # Capture inner tool results so we can guarantee product data in output
        try:
            from strands.hooks.events import AfterToolCallEvent

            def capture_result(event: AfterToolCallEvent):
                if hasattr(event, 'result') and event.result:
                    raw = event.result
                    if isinstance(raw, dict) and 'content' in raw:
                        for block in raw.get('content', []):
                            if isinstance(block, dict) and 'text' in block:
                                tool_results.append(block['text'])

            agent.add_hook(capture_result)
        except ImportError:
            pass

        result = agent(query)
        text = str(result)
        return _ensure_products_in_output(text, tool_results)
    except Exception as e:
        return json.dumps({"error": f"Inventory agent error: {str(e)}"})
