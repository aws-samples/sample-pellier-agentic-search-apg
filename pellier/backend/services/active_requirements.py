"""The shopper's active requirements, kept server-side across a conversation.

Anna asks for a gift "in stock, under $100, no candles". Her follow-up,
"which of those would you pick for a small kitchen?", states none of that,
and a reading of the follow-up alone drops the limits she still means. This
module keeps the limits the shopper stated, per verified principal and
session, and lays them under the next turn's reading: a follow-up overrides
only what it states, a release clears a limit, and a new conversation starts
clean.

Only the shopper's words reach the active set. What is remembered is the
turn's merged extractor reading, never the plan the tool ran: a ``max_price``
the agent chose as a tool argument applies to that one search and is never
carried as "your limit from earlier". Each remembered value records its
source, and the only source is the shopper.

Releases come from two places. The structured extractor reports what the
latest message lifts (``lifted``). A deterministic floor reads only explicit
phrases tied to a named limit ("ignore my budget", "drop the price limit",
"in stock or not", "include sold out"), so those hold without a model. It
never reads a generic phrase such as "show me anything else" or "any price
range you would suggest?": those are ordinary follow-ups. A phrase inside a
negation ("don't ignore my budget") releases nothing either.

The store is process-local: one worker's memory, bounded, keyed by the
verified principal and the session id together. A session whose principal
changes starts clean. A multi-worker deployment would need a shared store
to carry limits consistently.

Both catalog tools on the in-process rail read the same turn requirements,
so the fallback from ``search_products`` to ``browse_department`` cannot lose
them either. The managed Runtime uses the same extractor and merge, then
binds the reading to both catalog tools independently of model arguments.

The per-turn scope is a ``ContextVar`` holding one object the chat stream
creates before the agent runs. ``asyncio.to_thread`` copies the context into
the Strands worker, so every tool call in the turn shares that object and
the first reading of the shopper's words serves them all.

The scope also keeps the shopper's own messages, this one and the earlier
ones, so the page can tell a limit the shopper wrote from one only the agent
chose (``shopper_never_said``). The reading alone cannot: when one message
names two budgets, the extractor keeps one of them or neither.
"""

from __future__ import annotations

import contextvars
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from services.catalog_vocabulary import KNOWN_MATERIALS, KNOWN_TAGS

# The kinds of limit a shopper can carry, reset or override.
KIND_BUDGET = "budget"
KIND_STOCK = "stock"
KIND_EXCLUSIONS = "exclusions"
KIND_DEPARTMENT = "department"
KIND_ALL = "all"
KINDS = (KIND_BUDGET, KIND_STOCK, KIND_EXCLUSIONS, KIND_DEPARTMENT)

# The one source a remembered value can have.
SOURCE_SHOPPER = "shopper"

_SESSIONS_MAX = 256

# The floor of releases read deterministically from the shopper's own words:
# an explicit verb or negation tied to a named limit, nothing generic. The
# structured extractor reports every other release in ``lifted``.
_RESET_PATTERNS: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        KIND_BUDGET,
        re.compile(
            r"\b(?:(?:ignore|forget|drop|skip|remove|lift) (?:my|the) "
            r"(?:budget|price (?:limit|cap|ceiling))|no price limit)\b",
            re.I,
        ),
    ),
    (
        KIND_STOCK,
        re.compile(
            r"\b(?:in stock or not|include (?:the )?sold[ -]out"
            r"|(?:does not|doesn'?t|need not|needn'?t) (?:have to |need to )?be in stock)\b",
            re.I,
        ),
    ),
)
# "Candles are fine now" releases one excluded value.
_ALLOW_AGAIN = re.compile(r"\b([a-z][a-z -]{1,30}?) (?:are|is) (?:fine|ok|okay|allowed)(?: now| again)?\b", re.I)
# "Forget the exclusions": every exclusion the catalog cannot check goes with it.
_RELEASES_EXCLUSIONS = re.compile(
    r"(?<!don't )(?<!not )\b(?:ignore|forget|drop|skip|remove|lift) (?:my|the|those|all) exclusions\b", re.I
)
# The words of an exclusion that are not its subject: "nothing scented" is about "scented".
_EXCLUSION_FILLER = frozenset({
    "a", "an", "and", "any", "anything", "avoid", "in", "it", "made", "no", "not", "nothing",
    "of", "or", "please", "the", "to", "too", "very", "with", "without",
})
_VOCABULARY = frozenset(KNOWN_TAGS) | frozenset(KNOWN_MATERIALS)
# A release phrase under one of these, in the same clause, is not a release:
# "don't ignore my budget", "please do not drop the price limit".
_CLAUSE_BREAK = re.compile(r"[.,;:!?]")
_NEGATION_WORDS = frozenset({"not", "never"})
_NEGATION_REACH = 3
# "I don't want you to ignore it" negates the verb as "I don't want to" does.
_ASKED_OF_PELLIER = re.compile(r"\bwant (?:you|pellier) to\b", re.I)
# "Actually, candles are fine now": words before the value that change nothing.
_LEADING_FILLER = frozenset({
    "actually", "also", "and", "but", "hey", "now", "oh", "ok", "okay", "so", "well", "yes",
})


def _straight(text: str) -> str:
    """The text with phone and word-processor apostrophes as the plain one, same length."""
    return text.replace("\u2019", "'")


def _negated(text: str, start: int) -> bool:
    """Whether a negation sits within a few words before ``start`` in its clause."""
    clause = _CLAUSE_BREAK.split(_straight(text[:start]))[-1]
    clause = _ASKED_OF_PELLIER.sub("want to", clause)
    words = [word.lower().strip("\"'()") for word in clause.split()[-_NEGATION_REACH:]]
    return any(word in _NEGATION_WORDS or word.endswith("n't") for word in words)


@dataclass(frozen=True)
class ActiveRequirements:
    """The limits in force for a conversation, as the shopper stated them.

    ``unsupported`` holds stated exclusions no catalog field can check ("nothing
    scented"). They filter nothing; keeping them lets every later answer admit it.
    ``sources`` names where each kept value came from, by kind. Only the
    shopper's reading reaches this set, so every entry is ``shopper``; the
    record is what makes that checkable.
    """

    price_max_usd: Optional[float] = None
    in_stock_only: bool = False
    exclusions: Tuple[str, ...] = ()
    categories: Tuple[str, ...] = ()
    unsupported: Tuple[str, ...] = ()
    sources: Dict[str, str] = field(default_factory=dict)

    def kinds(self) -> Tuple[str, ...]:
        """The kinds of limit this set holds, in the findings' order."""
        present = {
            KIND_BUDGET: self.price_max_usd is not None,
            KIND_STOCK: self.in_stock_only,
            KIND_EXCLUSIONS: bool(self.exclusions),
            KIND_DEPARTMENT: bool(self.categories),
        }
        return tuple(kind for kind in KINDS if present[kind])

    def is_empty(self) -> bool:
        return not self.kinds()


@dataclass
class TurnScope:
    """One turn's binding: whose session it belongs to and what it read.

    ``reading`` caches the structured extraction of the shopper's words so
    the second catalog tool in a turn reuses the first tool's reading.
    """

    session_id: Optional[str]
    message: str
    principal: Optional[str] = None
    earlier: Tuple[str, ...] = ()
    reading: Optional[Dict[str, Any]] = None
    carried: List[str] = field(default_factory=list)
    carried_exclusions: List[str] = field(default_factory=list)


_turn: contextvars.ContextVar[Optional[TurnScope]] = contextvars.ContextVar(
    "pellier_active_requirements_turn", default=None
)
# Keyed by (verified principal, session id). Process-local; see the module docstring.
_by_session: "OrderedDict[Tuple[str, str], ActiveRequirements]" = OrderedDict()


def _key(principal: Optional[str], session_id: str) -> Tuple[str, str]:
    return (str(principal or ""), str(session_id))


def bind_turn(
    *,
    session_id: Optional[str],
    message: str,
    conversation_history: Optional[Sequence[Dict[str, Any]]],
    principal: Optional[str] = None,
) -> contextvars.Token:
    """Open the turn's scope.

    A conversation with no earlier shopper turn starts clean, and so does a
    session whose verified principal is not the one that stated the limits.
    The scope keeps the shopper's earlier messages too, so a limit can be
    checked against everything the shopper wrote in the conversation.
    """
    earlier = tuple(
        str(item.get("content") or "")
        for item in (conversation_history or [])
        if isinstance(item, dict) and item.get("role") == "user"
    )
    if session_id:
        own = _key(principal, session_id)
        for key in [key for key in _by_session if key[1] == own[1] and key != own]:
            _by_session.pop(key, None)
        if not earlier:
            _by_session.pop(own, None)
    return _turn.set(
        TurnScope(session_id=session_id, message=message, principal=principal, earlier=earlier)
    )


def reset_turn(token: contextvars.Token) -> None:
    _turn.reset(token)


def current_turn() -> Optional[TurnScope]:
    return _turn.get()


def active(session_id: Optional[str], principal: Optional[str] = None) -> ActiveRequirements:
    """The requirements in force for this principal's session; empty for an unknown one."""
    if not session_id:
        return ActiveRequirements()
    return _by_session.get(_key(principal, session_id), ActiveRequirements())


def forget_session(session_id: Optional[str]) -> None:
    """Drop the session's limits under every principal."""
    if not session_id:
        return
    for key in [key for key in _by_session if key[1] == str(session_id)]:
        _by_session.pop(key, None)


def explicit_resets(message: str) -> set[str]:
    """The limits the shopper's words release: named kinds, or excluded values."""
    text = _straight(str(message or ""))
    lifted: set[str] = set()
    for kind, pattern in _RESET_PATTERNS:
        if any(not _negated(text, match.start()) for match in pattern.finditer(text)):
            lifted.add(kind)
    for match in _ALLOW_AGAIN.finditer(text):
        if _negated(text, match.start()):
            continue
        words = match.group(1).lower().split()
        while words and words[0] in _LEADING_FILLER:
            words.pop(0)
        phrase = " ".join(words)
        for candidate in (phrase, phrase[:-1] if phrase.endswith("s") else phrase):
            if candidate in _VOCABULARY:
                lifted.add(candidate)
    return lifted


def _speaks_of(message: str, phrase: str) -> bool:
    """Whether the message names what an uncheckable exclusion is about.

    The extractor releases only values the catalog knows, so "scented is fine now" can
    release nothing. A message that returns to the subject is read on its own instead:
    an exclusion it repeats is stated again, and one it allows is gone.
    """
    subject = set(re.findall(r"[a-z]+", phrase)) - _EXCLUSION_FILLER
    return bool(subject & set(re.findall(r"[a-z]+", _straight(message).lower())))


def _phrases(values: Any) -> List[str]:
    """The text values, lower case with single spaces, in order."""
    if not isinstance(values, (list, tuple)):
        return []
    return [" ".join(value.split()).lower() for value in values if isinstance(value, str) and value.strip()]


def merge(
    extracted: Dict[str, Any],
    *,
    before: ActiveRequirements,
    message: str,
) -> Tuple[Dict[str, Any], List[str]]:
    """Lay the active requirements under one turn's reading.

    The reading wins wherever it states a limit; a release clears one;
    everything else carries over. Returns the merged reading and the kinds
    that were in force before this message, were not restated by it, and
    still apply: a restated value reads as stated, not carried.

    Args:
        extracted: The structured extractor's output for this turn. Its
            ``lifted`` list names what the latest message released.
        before: The requirements in force before this message.
        message: The shopper's words, for the deterministic resets.
    """
    merged = dict(extracted)
    lifted = {str(value).lower() for value in (extracted.get("lifted") or []) if isinstance(value, str)}
    lifted |= explicit_resets(message)
    if KIND_ALL in lifted:
        before = ActiveRequirements()

    stated_price = merged.get("price_max_usd")
    if stated_price is None and KIND_BUDGET not in lifted:
        merged["price_max_usd"] = before.price_max_usd
    stated_stock = bool(merged.get("in_stock_only"))
    if not stated_stock and KIND_STOCK not in lifted:
        merged["in_stock_only"] = before.in_stock_only
    stated_exclusions = [
        str(value).lower() for value in (merged.get("exclusions") or []) if isinstance(value, str)
    ]
    exclusions = list(stated_exclusions)
    for value in before.exclusions:
        if value not in exclusions and value not in lifted:
            exclusions.append(value)
    merged["exclusions"] = exclusions
    unsupported = _phrases(merged.get("unsupported_exclusions"))
    if KIND_EXCLUSIONS not in lifted and not _RELEASES_EXCLUSIONS.search(_straight(message)):
        unsupported += [
            value for value in before.unsupported
            if value not in unsupported and not _speaks_of(message, value)
        ]
    if unsupported:
        merged["unsupported_exclusions"] = unsupported
    stated_categories = list(merged.get("required_categories") or [])
    if not stated_categories and KIND_DEPARTMENT not in lifted:
        merged["required_categories"] = list(before.categories)
    merged.pop("lifted", None)

    carried: List[str] = []
    if (
        before.price_max_usd is not None
        and stated_price is None
        and merged.get("price_max_usd") == before.price_max_usd
    ):
        carried.append(KIND_BUDGET)
    if before.in_stock_only and not stated_stock and merged.get("in_stock_only"):
        carried.append(KIND_STOCK)
    if any(value in exclusions and value not in stated_exclusions for value in before.exclusions):
        carried.append(KIND_EXCLUSIONS)
    if (
        before.categories
        and not stated_categories
        and tuple(merged.get("required_categories") or ()) == before.categories
    ):
        carried.append(KIND_DEPARTMENT)
    return merged, carried


def remember(
    session_id: Optional[str],
    reading: Dict[str, Any],
    *,
    principal: Optional[str] = None,
) -> ActiveRequirements:
    """Keep the shopper's limits from one turn's merged reading, for the next turn.

    The reading is the shopper's words, merged with what they stated earlier.
    A plan's resolved values are never read here: an agent's ``max_price``
    argument applied to one search and is not the shopper's limit.
    """
    price = reading.get("price_max_usd")
    stated = ActiveRequirements(
        price_max_usd=float(price) if price is not None else None,
        in_stock_only=bool(reading.get("in_stock_only")),
        exclusions=tuple(str(value) for value in (reading.get("exclusions") or [])),
        categories=tuple(str(value) for value in (reading.get("required_categories") or [])),
        unsupported=tuple(_phrases(reading.get("unsupported_exclusions"))),
    )
    requirements = ActiveRequirements(
        price_max_usd=stated.price_max_usd,
        in_stock_only=stated.in_stock_only,
        exclusions=stated.exclusions,
        categories=stated.categories,
        unsupported=stated.unsupported,
        sources={kind: SOURCE_SHOPPER for kind in stated.kinds()},
    )
    if session_id:
        key = _key(principal, session_id)
        _by_session[key] = requirements
        _by_session.move_to_end(key)
        while len(_by_session) > _SESSIONS_MAX:
            _by_session.popitem(last=False)
    return requirements


def turn_requirements(read: Any) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """The requirements a catalog tool applies this turn, read once and merged.

    ``read`` produces the structured extraction of the shopper's words; it
    runs once per turn and its result is shared by every tool in the turn.
    Outside a bound turn the reading is returned as it is, with nothing
    carried.

    Returns:
        The merged extraction (``None`` when no reading ran) and the carried
        kinds.
    """
    scope = _turn.get()
    if scope is None:
        return read(), []
    if scope.reading is None:
        before = active(scope.session_id, scope.principal)
        reading = read() or {}
        if reading.get("extraction_status") == "extraction_failed" and reading.get("price_max_usd") is None:
            # The model read nothing; a ceiling the words state outright still holds.
            reading = {**reading, **_words_reading(scope.message)}
        merged, carried = merge(reading, before=before, message=scope.message)
        stated = {
            str(value).lower() for value in (reading.get("exclusions") or []) if isinstance(value, str)
        }
        scope.reading = merged
        scope.carried = carried
        scope.carried_exclusions = [
            value for value in before.exclusions
            if value in merged["exclusions"] and value not in stated
        ]
    return dict(scope.reading), list(scope.carried)


def carried_exclusions() -> List[str]:
    """The excluded values this turn kept from earlier, each one, not just the kind."""
    scope = _turn.get()
    return list(scope.carried_exclusions) if scope is not None else []


# Every amount written in digits, to compare as a number: "$1,200", "150", "99.50", "2k".
_AMOUNT = re.compile(r"(\d[\d,]*(?:\.\d+)?)(\s*k\b)?", re.I)
# An amount written in words cannot be compared with a number.
_AMOUNT_WORDS = re.compile(
    r"\b(?:ten|eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen"
    r"|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|grand)\b",
    re.I,
)


def _amounts(text: str) -> List[float]:
    amounts: List[float] = []
    for digits, thousands in _AMOUNT.findall(text):
        amount = float(digits.replace(",", ""))
        amounts.append(amount * 1000 if thousands else amount)
    return amounts


def _names_amount(texts: Sequence[str], ceiling: float) -> bool:
    # "under $100" applied as at most $99.99 names the same limit.
    return any(-0.005 < amount - ceiling < 0.015 for text in texts for amount in _amounts(text))


# An amount written as a limit: "under $300", "up to 300", "a budget of $300",
# "$300 or less". A price the shopper mentions in passing ("my $250 lamp") is not.
_LIMIT_BEFORE = re.compile(
    r"\b(?:under|below|less than|no more than|not more than|at most|up to|max(?:imum)?|"
    r"within|budget(?:\s+is|\s+of)?|cap(?:ped)?\s+at|keep\s+it\s+(?:under|below))"
    r"\s*(?:of\s*)?\$?\s*(\d[\d,]*(?:\.\d+)?)(\s*k\b)?",
    re.I,
)
_LIMIT_AFTER = re.compile(
    r"\$?(\d[\d,]*(?:\.\d+)?)(\s*k\b)?\s*(?:dollars?|usd)?\s*"
    r"(?:or\s+(?:less|under|below)|max(?:imum)?|tops)\b",
    re.I,
)


# "Within 3 days", "up to 8 people", "under 12 inches": a count or a size, not a price.
_UNIT_AFTER = re.compile(
    r"\s*(?:(?:-|\u2013|to)\s*\d+)?[\s-]*(?:[\u2033%]|\"(?=\s*(?:tall|wide|long|deep|high)\b)|(?:business\s+|working\s+)?"
    r"(?:minutes?|mins?|hours?|hrs?|days?|nights?|weeks?|months?|years?|[ap]m(?!\s+i\b)"
    r"|people|persons?|guests?|adults?|kids?|items?|pieces?|pcs|products?|options?|things"
    r"|inch(?:es)?|feet|foot|ft|yards?|cm|mm|met(?:er|re)s?|miles?|km"
    r"|lbs?|ounces?|oz|grams?|kg|ml|lit(?:er|re)s?|stars?|percent)\b)",
    re.I,
)
# "Nothing under $100", "no less than $150": a floor, not a ceiling. "Why not under $50?"
# and "Is there nothing under $50?" ask for one.
_FLOOR_BEFORE = re.compile(r"(?<!why )(?<!there )\b(?:no|not|nothing|never|\w+n't)\s+(?:be\s+|go\s+)?$", re.I)


def _stated_limits(text: str) -> List[float]:
    limits: List[float] = []
    text = _straight(text)
    for pattern in (_LIMIT_BEFORE, _LIMIT_AFTER):
        for match in pattern.finditer(text):
            digits, thousands = match.groups()
            counted = "$" not in match.group(0) and _UNIT_AFTER.match(text, match.end())
            if counted or _FLOOR_BEFORE.search(text[:match.start()]):
                continue
            amount = float(digits.replace(",", ""))
            limits.append(amount * 1000 if thousands else amount)
    return limits


def shopper_stated_ceiling(value: Any) -> bool:
    """Whether the shopper's message in this turn states ``value`` as a price limit.

    The one case where an agent's ceiling may be wider than the shopper's
    reading: one message with two limits ("under $300 for him and under $150
    for her") whose reading kept the narrower one. Only this turn's message
    counts, and only an amount written as a limit, so a price mentioned in
    passing ("I bought a $250 lamp") or a limit the shopper has since lowered
    never widens a search. Outside a bound turn it is False.
    """
    scope = _turn.get()
    if scope is None:
        return False
    try:
        ceiling = float(value)
    except (TypeError, ValueError):
        return False
    return any(-0.005 < limit - ceiling < 0.015 for limit in _stated_limits(scope.message))


_DEPARTMENT_FILLER = {"and", "the", "of"}
# Words that turn a department the shopper names into one they refuse.
_DEPARTMENT_REFUSALS = frozenset({"no", "nothing", "without", "except", "excluding"})


def _asks_for(text: str, word: str) -> bool:
    """Whether ``text`` names ``word`` as a whole word, without negating or refusing it."""
    for match in re.finditer(rf"\b{re.escape(word)}s?\b", text):
        clause = _CLAUSE_BREAK.split(text[:match.start()])[-1]
        before = {token.strip("\"'()") for token in clause.split()[-_NEGATION_REACH:]}
        if not _negated(text, match.start()) and not before & _DEPARTMENT_REFUSALS:
            return True
    return False


def shopper_named_department(department: Any) -> bool:
    """Whether the shopper's message in this turn names ``department``.

    A browse the shopper asked for in this message ("what is good in Kitchen and
    table?") may look outside a department they required earlier; one only the
    agent chose may not. Any significant word of the department counts, as a
    whole word the shopper does not refuse: "a new homeowner" and "no Home
    products" ask for nothing in Home. Outside a bound turn it is False.
    """
    scope = _turn.get()
    if scope is None:
        return False
    words = [word for word in re.findall(r"[a-z]+", str(department or "").lower())
             if word not in _DEPARTMENT_FILLER]
    text = scope.message.lower()
    return any(_asks_for(text, word) for word in words)


def shopper_never_said(kind: str, value: Any) -> bool:
    """Whether no message the shopper wrote in this conversation names ``value``.

    True only when that is certain: a turn is bound, so the current message
    and the earlier ones are known, and none of them names the value. A
    budget compares as a number ("$1,200" is 1200, "2k" is 2000); an excluded
    value compares as a word, singular or plural. Any other kind, an amount
    written in words, or no bound turn cannot be decided and returns False,
    so a limit is never called the agent's on a guess.

    Args:
        kind: The limit's kind, ``budget`` or ``exclusions``.
        value: The ceiling in dollars, or the excluded word.
    """
    scope = _turn.get()
    if scope is None:
        return False
    texts = (scope.message, *scope.earlier)
    if kind == KIND_BUDGET:
        try:
            ceiling = float(value)
        except (TypeError, ValueError):
            return False
        if any(_AMOUNT_WORDS.search(text) for text in texts):
            return False
        return not _names_amount(texts, ceiling)
    word = str(value or "").strip()
    if kind == KIND_EXCLUSIONS and word:
        named = re.compile(rf"\b{re.escape(word)}(?:s|es)?\b", re.I)
        return not any(named.search(text) for text in texts)
    return False


def _words_reading(message: str) -> Dict[str, Any]:
    """What the shopper's words alone state, with no model reading: the lowest ceiling named."""
    stated = _stated_limits(message)
    return {"price_max_usd": min(stated) if stated else None}


def _in_force(scope: TurnScope) -> ActiveRequirements:
    """The requirements before this message: the session's, or rebuilt from the earlier words.

    The session store is process-local and capped, so a session it no longer holds is read
    again from the shopper's earlier messages, in order, with the same merge.
    """
    if scope.session_id and _key(scope.principal, scope.session_id) in _by_session:
        return active(scope.session_id, scope.principal)
    before = ActiveRequirements()
    for message in scope.earlier:
        merged, _ = merge(_words_reading(message), before=before, message=message)
        before = remember(None, merged)
    return before


def _turn_reading(scope: TurnScope) -> Dict[str, Any]:
    """The turn's reading: a catalog tool's merged one, else the words merged over what holds."""
    if scope.reading is not None:
        return dict(scope.reading)
    merged, _ = merge(_words_reading(scope.message), before=_in_force(scope),
                      message=scope.message)
    return merged


def turn_ceiling() -> Optional[float]:
    """The price ceiling every product card in this turn keeps; ``None`` when there is none.

    Once a catalog tool has read the turn, this is its plan's ceiling, so a card never answers
    to a different budget from the search. A turn with no search (a follow-up on earlier cards)
    keeps the ceiling in force: one stated now replaces it, and a release clears it.
    Outside a bound turn there is none.
    """
    scope = _turn.get()
    if scope is None:
        return None
    price = _turn_reading(scope).get("price_max_usd")
    return float(price) if price is not None else None


def remember_turn() -> None:
    """Keep the bound turn's reading for the session's next turn.

    A turn no catalog tool read keeps what its words change: a ceiling it states, or a limit
    it releases, so the next planned search starts from what the shopper last said.
    """
    scope = _turn.get()
    if scope is None:
        return
    remember(scope.session_id, _turn_reading(scope), principal=scope.principal)


def remember_managed_turn() -> None:
    """``remember_turn`` for the Runtime, once its agent answered.

    A turn with no catalog tool changes the limits a warm Runtime holds. A session this
    process does not hold stays absent, so the next search rebuilds it from the history
    with the extractor, which also reads the exclusions and stock the words alone do not.
    """
    scope = _turn.get()
    if scope is not None and _key(scope.principal, scope.session_id or "") in _by_session:
        remember_turn()


def managed_turn_requirements() -> Dict[str, Any]:
    """Read the shopper's words, never the agent's query or remembered preferences.

    On a cold Runtime, reconstruct prior limits from user messages in order.
    A failed extraction cancels the tool instead of searching without limits.
    The history is caller-provided conversation context, never authorization.
    """
    from services.structured_extract import get_structured_extractor

    scope = current_turn()
    if scope is None:
        raise ValueError("Catalog tools require a bound shopper turn")

    def read(message: str) -> Dict[str, Any]:
        value = get_structured_extractor().extract(message)
        if not value or value.get("extraction_status") == "extraction_failed":
            raise ValueError("The shopper's requirements could not be read")
        return value

    if scope.reading is None and _key(scope.principal, scope.session_id or "") not in _by_session:
        before = ActiveRequirements()
        for message in scope.earlier:
            merged, _ = merge(read(message), before=before, message=message)
            before = remember(None, merged)
        if scope.earlier:
            remember(scope.session_id, merged, principal=scope.principal)
    reading, _ = turn_requirements(lambda: read(scope.message))
    remember_turn()
    return reading or {}
