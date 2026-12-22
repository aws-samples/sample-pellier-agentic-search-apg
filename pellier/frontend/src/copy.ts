// Pellier frontend user-facing copy.
//
// This module is the single source of truth for every customer-facing string
// authored by the storefront UI. Announcement bar, nav, hero intents,
// reasoning chips, banners, modals, footer, and error strings all live here.
//
// All strings in this module must satisfy the storefront copy rules:
//   - no emoji
//   - no em dashes (use regular hyphens)
//   - none of the forbidden words listed in storefront.md
//
// The companion scanner lives at src/__tests__/copy.test.ts (or .mjs).

import { formatCount } from './utils/count'

/** The short Storefront tour: three stops, each ringing one control. */
export const TOUR = {
  DIALOG_LABEL: "Pellier tour",
  SKIP: "Skip",
  BACK: "Back",
  NEXT: "Next",
  DONE: "Done",
  REPLAY: "Show the tour",
  progress: (step: number, total: number): string => `${step} of ${total}`,
  /**
   * Four short chapters, each seen once. `storefront` opens on a first visit;
   * the others open when the part of the page they describe first appears.
   */
  CHAPTERS: {
    storefront: [
      {
        id: "ask-pellier",
        title: "Ask Pellier",
        body: "Ask in your own words. Choose a shopper in the panel, and Pellier answers from the store's records in Aurora PostgreSQL.",
      },
      {
        id: "builder-view",
        title: "Builder view",
        body: "On by default. Each answer shows who answered, the tools Pellier called and how the results ranked.",
      },
      {
        id: "operator",
        title: "The Operator",
        body: "The staff desk. A store credit waits here until a person approves or declines it.",
      },
      {
        id: "choose-shopper",
        title: "Choose a shopper",
        body: "Choosing a shopper signs you in as them and offers their questions. Ask one, and Builder view shows how Pellier got to its answer.",
      },
    ],
    answer: [
      {
        id: "who-asked",
        title: "Who asked",
        body: "Who the server found behind this turn. It reads the signed token, never the shopper chosen on screen.",
      },
      {
        id: "how-answered",
        title: "How Pellier answered",
        body: "Open this for each step: where the Router sent the request, then every tool call.",
      },
      {
        id: "how-ranked",
        title: "How it ranked",
        body: "Each product's full-text rank and its rank by meaning. The line at the top names the ranking method, and any filter that removed products is counted under it.",
      },
    ],
    desk: [
      {
        id: "desk-sections",
        title: "Clients and Reviews",
        body: "Clients holds each customer's record. Reviews holds the proposed credits, and counts the ones waiting for a person.",
      },
      {
        id: "asked-in-chat",
        title: "Asked in chat",
        body: "A request handed over from Ask Pellier. It names no amount. Ask Pellier may ask for a credit. It may not give one.",
      },
      {
        id: "investigate",
        title: "Investigate",
        body: "Runs the Investigator, then the Advisor. The Advisor may propose one store credit for a person to decide. Then it stops.",
      },
    ],
    proposal: [
      {
        id: "records-show",
        title: "What the records show",
        body: "The Investigator's summary of what it read, in its own words. Anything it could not find is listed apart.",
      },
      {
        id: "three-checks",
        title: "Three checks",
        body: "Three separate answers: did a person approve, did Cedar allow it, and what did Aurora record.",
      },
      {
        id: "decision",
        title: "Your decision",
        body: "Approve records your decision. No credit is written yet. Execute comes next, and Cedar is asked when the credit goes through the Gateway.",
      },
    ],
  },
} as const;

/** The announcement bar's store notes, in turn. Service leads: with reduced motion it is the only one shown. */
export const ANNOUNCEMENTS = [
  { VERB: "Service", TEXT: "Careful packaging, complimentary shipping over $150, and clear 30-day returns." },
  { VERB: "The house edit", TEXT: "Linen, leather, ceramic, and small useful objects chosen for unhurried weekends." },
  { VERB: "Travel edit", TEXT: "Packable linen, leather carry, and sun-ready accessories for long weekends and warm-weather escapes." },
  { VERB: "Gift service", TEXT: "Candles, ceramics, and wrapped objects for housewarmings, milestones, and just-because notes." },
  { VERB: "Home rituals", TEXT: "Stoneware, soft linen, and quiet light for the objects you reach for every day." },
  { VERB: "Concierge", TEXT: "Ask for a packing list, a gift shortlist, or a home ritual and Pellier will build the edit with you." },
] as const;

export const ANNOUNCEMENT_CONTROLS = {
  PAUSE: "Pause the store notes",
  PLAY: "Play the store notes",
} as const;

export const PAGE_TITLE = "Pellier Resort Edit";

// Top nav (Requirement 1.2.1)
export const NAV = {
  HOME: "Home",
  SHOP: "Shop",
  STORYBOARD: "Storyboard",
  STORIES: "Stories",
  DISCOVER: "Discover",
  ABOUT: "About",
  ACCOUNT: "Account",
  ASK_PELLIER: "Ask Pellier",
  WORDMARK: "Pellier",
  /** The staff desk, where a person approves or declines a shopper's request. */
  OPERATOR: "Pellier Operator",
} as const;

// Account button labels (Requirement 1.2.2, 1.2.3)
export const ACCOUNT_LABEL_SIGNED_OUT = "Account";
export const accountLabelSignedIn = (givenName: string): string =>
  `Hi, ${givenName}`;

/**
 * Choosing a shopper, in the Ask Pellier panel or the header's window.
 * Choosing signs in with that shopper's demo account and opens their edit;
 * browsing without choosing stays signed out.
 */
export const HERO_CONCIERGE = {
  /**
   * Stated where the choice is made. The choice performs a real sign-in, and
   * every governed check reads the signed token it produced, never this click.
   * The Builder view shows that verified principal on every turn.
   */
  IDENTITY_BOUNDARY:
    "Choosing a shopper signs you in with their demo account. Pellier trusts the signed token, not this choice.",
  SIGNING_IN: "Signing in",
  FAILED: "That sign-in did not complete. Try again, or use the sign-in page.",
} as const;

/**
 * The edge refused a request before it reached Pellier: this network sent more requests
 * than the firewall allows in a few minutes. Waiting is the remedy, so the sentence says so.
 */
export const REQUESTS_LIMITED =
  "Pellier is limiting requests from this network for a few minutes. Try again shortly.";

/**
 * The storefront's editorial feature: three store-wide slides the shopper
 * pages through by hand. Each one offers a request to Ask Pellier; asking is
 * an explicit click, never on load. Nothing here names a shopper: the
 * signed-in shopper's edit is the collection's own title.
 */
export const EDITORIAL_FEATURE = {
  LABEL: "Pellier features",
  PREVIOUS: "Previous feature",
  NEXT: "Next feature",
  slides: [
    {
      EYEBROW: "Gifts under $100",
      HEADLINE: "For a new home.",
      ACCENT: ".",
      LEDE: "A first cup of coffee. A table set for two. Find a gift they'll use every morning.",
      CTA: "Find a housewarming gift",
      PROMPT: "A housewarming gift. In stock, $100 or less.",
      IMAGE: "/products/hero-anna.png",
      ALT: "A wrapped gift with a pink ribbon on a wooden stool beside a stoneware vase.",
    },
    {
      EYEBROW: "The table and slow mornings",
      HEADLINE: "Made for slow mornings.",
      ACCENT: ".",
      LEDE: "Stoneware, linen and the small things you reach for first. Ask for what the table needs.",
      CTA: "Set the table",
      PROMPT: "Stoneware and linen for the table and slow mornings.",
      IMAGE: "/products/hero-theo.png",
      ALT: "A table laid with stoneware and linen in morning light.",
    },
    {
      EYEBROW: "For the trip",
      HEADLINE: "Pieces that travel.",
      ACCENT: ".",
      LEDE: "Packable linen, leather and natural fibers for a long weekend away.",
      CTA: "Pack for a weekend",
      PROMPT: "Linen and leather pieces for a long weekend trip.",
      IMAGE: "/products/hero-marco.png",
      ALT: "Linen and leather travel pieces laid out for a weekend away.",
    },
  ],
} as const;

/**
 * The bar: agentic search, where a search and a question are the same thing.
 * The chips are the moments the storefront shops by, named as the store names
 * them in VOICE.md, until a shopper is signed in.
 */
export const ASK_BAR = {
  LABEL: "Search or ask Pellier", // copy-allow: search-as-verb
  PLACEHOLDER: "Search or ask Pellier…", // copy-allow: search-as-verb
  SEND: "Send",
  TRY: "Try",
  promptsFor: (displayName: string): string => `Suggestions for ${displayName}`,
  MOMENTS: [
    "For the trip",
    "For the table and slow mornings",
    "Gifts under $100",
    "Home comforts",
    "Everyday basics",
    "Made to last",
  ],
} as const;

/**
 * The home grid pages through the whole catalog, twelve pieces a page. Page 1
 * is the edit: "This week at Pellier", or the signed-in shopper's edit
 * (`SHOPPER.edit`); the later pages are the rest of the catalog.
 */
export const HOME_GRID = {
  TITLE: "This week at Pellier",
  MORE: "More from Pellier",
  pieces: (total: number): string => `${formatCount(total)} ${total === 1 ? "piece" : "pieces"}`,
  /** The pieces this page shows, as a range: "13–24 of 100". */
  range: (first: number, last: number, total: number): string => `${formatCount(first)}–${formatCount(last)} of ${formatCount(total)}`,
  UNAVAILABLE_EYEBROW: "Collection unavailable",
  UNAVAILABLE_TITLE: "The collection is taking a moment.",
  UNAVAILABLE_BODY: "We couldn’t load the latest pieces. Please try again in a moment.",
  RELOAD: "Reload collection",
  EMPTY_EYEBROW: "No pieces to show just now",
  EMPTY_BODY: "The collection returned no pieces for this edit. Choose another shopper or check back shortly.",
  LOADING: "Loading the collection",
} as const;

/** The control under the home grid that moves between its pages. */
export const PAGER = {
  LABEL: "Pages of the collection",
  PREVIOUS: "Previous",
  NEXT: "Next",
  page: (n: number): string => `Page ${n}`,
  /** On a phone the numbers give way to one line. */
  status: (page: number, pages: number): string => `Page ${page} of ${pages}`,
} as const;

/**
 * The Ask Pellier panel. The four shoppers are chosen here, in lab order;
 * the subtitle names the shopper the server verified, never the click.
 */
export const ASK_PANEL = {
  TITLE: "Ask Pellier",
  PICK: "Pick a customer to start",
  SIGNED_IN_AS: "Signed in as",
  /** Opens the other three shoppers beside the signed-in one. */
  SWITCH: "Switch shopper",
  /** The panel's one menu: who is signed in, and the session facts. */
  SESSION: "Session",
  SESSION_DETAILS: "Session details",
  accountFor: (name: string): string => `${name}, shopper and session`,
  /** A fresh conversation as the same shopper, quoted by the Lab 3 guide. */
  NEW_CONVERSATION: "New conversation",
  newConversationStarted: (name: string): string =>
    `New conversation. You are still signed in as ${name}.`,
  NEW_CONVERSATION_FAILED: "Pellier couldn't start a new conversation. This one is still open.",
  /** Signed out, docked beside the page: the home bar is to the left. */
  EMPTY_DOCKED:
    "Search from the box on the left, or choose a shopper below to follow their story: finding, checking stock, remembering, then asking a person before money moves.", // copy-allow: search-as-verb
  /** Signed out, stacked under the page on a phone: the home bar is at the top. */
  EMPTY_STACKED:
    "Search from the box at the top of the page, or choose a shopper below to follow their story: finding, checking stock, remembering, then asking a person before money moves.", // copy-allow: search-as-verb
} as const;

/** The pairing the answer names, added to the bag together. Prices are per piece; the total is their sum. */
export const PAIR = {
  LABEL: "The pair from this answer",
  together: (total: string): string => `${total} together`,
  ADD_BOTH: "Add both",
  ADDED: "In your bag",
  addBothFor: (first: string, second: string): string => `Add ${first} and ${second} to your bag`,
} as const;

/**
 * The results view: a question from the home bar or the dock fills the page
 * grid with the pieces that answer came from: the answer's picks first, then
 * the result's own order. Every number is the turn's own evidence.
 */
export const RESULTS = {
  TITLE: "Pieces that fit",
  query: (query: string): string => `\u201c${query}\u201d`,
  BACK: "Storefront",
  BACK_TO_RESULTS: "Back to the pieces",
  MORE: "More pieces that fit",
  shown: (count: number): string => `${formatCount(count)} ${count === 1 ? "piece" : "pieces"}`,
  FROM_EARLIER: "from earlier",
  ADDED_BY_PELLIER: "added by Pellier",
  LIMITS: "Requirements",
  addToBag: (name: string): string => `Add ${name} to your bag`,
  addedToBag: (name: string): string => `${name} is in your bag`,
  CLEAR: "Show the whole store",
  GRID: "Pieces that fit",
  LOADING: "Loading the pieces",
  STARTING: "Sending your request",
  EMPTY_TITLE: "Nothing fits all of that right now.",
  emptyLeftOut: (parts: readonly string[]): string => `Left out: ${parts.join(", ")}.`,
  EMPTY_HINT: "Try a higher budget or one fewer requirement.",
  EMPTY_NO_COUNTS: "Nothing matched that request. Try other words or one fewer requirement.",
  FAILED: "That request did not finish, so the pieces below are from before.",
  FAILED_STORE: "That request did not finish. The store is as it was.",
  CARDS_FAILED: "The pieces could not be loaded just now.",
  RETRY: "Try again",
  /** The tag on a card the answer recommended; those cards lead the grid. */
  PICK: "Pellier's pick",
  /** The grid shows twelve pieces first, so its rows are full. */
  showAll: (count: number): string => `Show all ${count} pieces`,
  /** Builder view: which of the turn's catalog calls "How it ranked" shows. */
  RANKED_CALLS: "How each call ranked",
  /** Builder view: what each pill says its search was, from the receipt's retry facts. */
  FIRST_ATTEMPT: "First try",
  laterAttempt: (n: number): string => `Try ${n}`,
  retry: (dropped: readonly string[]): string =>
    dropped.length > 0 ? `Tried again without the words ${dropped.join(", ")}` : "Tried again",
} as const;

/**
 * What the storefront stands for, in four claims. Each links to a page that
 * explains it; do not add a claim without one.
 */
export const PELLIER_APPROACH = {
  EYEBROW: "The Pellier approach",
  TITLE_TOP: "Considered pieces.",
  TITLE_BOTTOM: "Clear reasons.",
  ACCENT: "reasons",
  BODY:
    "A little context makes choosing easier. Explore the pieces, understand the details, and find what feels right for you.",
  CTA_LABEL: "About Pellier",
  CTA_HREF: "/about",
  IMAGE: "/products/landing-approach-atelier.png",
  IMAGE_ALT:
    "A leather holdall on a pale wood workbench beside a roll of burlap, a stitching awl and a spool of waxed thread",
  PILLARS: [
    {
      title: "A reason for every recommendation",
      body: "Explore the catalog details and sources behind the pieces we suggest.",
      linkLabel: "How Pellier answers",
      href: "/about",
    },
    {
      title: "Personal, on your terms",
      body: "Start with your taste, your plans, or a gift in mind. Choose what you share with Pellier.",
      linkLabel: "Meet Pellier",
      href: "/about",
    },
    {
      title: "Details worth a closer look",
      body: "Linen, leather, stoneware. Compare the materials, price, and availability of each piece.",
      linkLabel: "Explore the collection",
      href: "/#shop",
    },
    {
      title: "Pieces for everyday rituals",
      body: "A slower morning, a weekend away, a thoughtful gift. Find an edit for the moment.",
      linkLabel: "Explore the stories",
      href: "/storyboard",
    },
  ],
} as const;

/**
 * Product detail page (`/product/:id`).
 *
 * Every claim here is either structural chrome or a label over a value the
 * page actually read. The availability copy is deliberately split three
 * ways (reading, read, not read) because "not read" must never be
 * rendered as "out of stock". `ON_HAND_LABEL` and `WAREHOUSE_CAPTION` name
 * their source column so a shopper-facing number stays traceable to Aurora.
 */
export const PRODUCT_DETAIL = {
  BREADCRUMB_ROOT: "Pellier",
  ADD_TO_BAG: "Add to bag",
  ASK_LABEL: "Ask Pellier about this piece",
  askQuestion: (name: string): string => `Tell me about the ${name}.`,
  DESCRIPTION_HEADING: "About this piece",
  DESCRIPTION_UNAVAILABLE:
    "Notes for this piece could not be read just now.",
  AVAILABILITY_HEADING: "Availability",
  AVAILABILITY_SOURCE: "Checked just now",
  AVAILABILITY_READING: "Reading inventory",
  AVAILABILITY_UNAVAILABLE:
    "Inventory was not read for this piece, so no stock figure is shown.",
  ON_HAND_LABEL: "units on hand",
  WAREHOUSE_CAPTION:
    "Counts by warehouse at the moment this page was read.",
  WAREHOUSE_EMPTY: "No warehouse holds this piece right now.",
  shipWindow: (min: number, max: number): string =>
    min === max ? `Ships in ${min} days` : `Ships in ${min} to ${max} days`,
  IN_STOCK: "In stock.",
  SOLD_OUT: "Sold out at every warehouse.",
  /** The warehouse that holds the piece and ships it soonest. */
  dispatch: (city: string, min: number, max: number): string =>
    `In stock. Ships from ${city} in ${min === max ? min : `${min} to ${max}`} ${max === 1 ? "day" : "days"}.`,
  WHY_HEADING: "Why this piece",
  SIGNALS_HEADING: "Details at a glance",
  MORE_HEADING: "More from the collection",
  UNAVAILABLE_TITLE: "We couldn’t load this piece",
  UNAVAILABLE_BODY:
    "Its details are unavailable just now. Try again, or return to the collection.",
  NOT_FOUND_TITLE: "This piece is not in the edit",
  NOT_FOUND_BODY:
    "The catalog has no piece with that number. Browse the current edit instead.",
  NOT_FOUND_ACTION: "Back to the floor",
} as const;

// Product grid section header that reveals on scroll (parallax).
export const PRODUCT_GRID_HEADER = {
  EYEBROW: "Picked for resort season",
  TITLE: "Things worth discovering",
  SORT_LABEL: "Sort: Most loved",
} as const;

// Sign-in strip (Requirement 1.4.1)
export const SIGN_IN_STRIP = {
  EYEBROW: "YOUR ACCOUNT",
  HEADLINE: "Sign in and watch Pellier tailor the storefront to you.",
  CTA: "Sign in for personalized visions",
  DISMISS: "Not now",
} as const;

// Reasoning chip copy (Requirement 1.7). The pricing style exposes its urgent
// clause separately so the UI can render it in terracotta.
export const reasoningPicked = (reason: string): string =>
  `Picked because ${reason}`;

export const reasoningMatched = (
  attr1: string,
  attr2: string,
  attr3: string,
): string => `Matched on: ${attr1}, ${attr2}, ${attr3}`;

export interface PricingReasoning {
  lead: string;
  urgent: string;
}
export const reasoningPricing = (
  amountBelow: number,
  unitsLeft: number,
): PricingReasoning => ({
  lead: `Price watch: $${amountBelow} below category average.`,
  urgent: `Only ${unitsLeft} left.`,
});

export const reasoningContext = (text: string): string => text;

export const REASONING = {
  picked: reasoningPicked,
  matched: reasoningMatched,
  pricing: reasoningPricing,
  context: reasoningContext,
  DEFAULT_CONTEXT: "Gift-ready: signature packaging, arrives tomorrow",
} as const;

// The Stories page: the editors' note opens it, then one story per customer, in lab
// order, each beside its picture. `id` is the story's anchor on the page.
export interface Story {
  id: string;
  who: string;
  title: string;
  body: string;
  imageUrl: string;
  imageAlt: string;
}
export const STORIES_PAGE = {
  TITLE: "A few familiar faces.",
  LEAD:
    "A store that knows its floor should understand \u201ca linen piece that travels well\u201d as readily as \u201clinen camp shirt.\u201d You know what you want before you know its name.",
} as const;
export const STORIES: Story[] = [
  {
    id: "field-note-anna",
    who: "Anna, a gift-giver",
    title: "On gifting as a practiced art.",
    body: "Anna is choosing a housewarming gift for $100 or less. It needs to be in stock, and candles are off the list. Even when she asks for another idea, those requirements still matter.",
    imageUrl: "/products/story-edit.png",
    imageAlt: "Linen fabrics in white, oat, sage, charcoal and grey fanned across a pale wood table, with a stoneware cup, a coiled leather strap and black shears",
  },
  {
    id: "field-note-marco",
    who: "Marco, a regular",
    title: "On checking before the trip.",
    body: "Seven orders, from a Hadley linen shirt to a leather holdall, point to travel. Before his next trip, Marco wants the count in Brooklyn and the dispatch window. A piece the store does not carry needs a different answer from one that is sold out.",
    imageUrl: "/products/story-summer.png",
    imageAlt: "A folded linen shirt tied with twine and dried wheat on an oak window ledge, a charcoal stoneware mug beside it",
  },
  {
    id: "field-note-theo",
    who: "Theo, a slow shopper",
    title: "On caring for what you keep.",
    body: "Theo's orders trace a path from a brass incense holder to ceramic tumblers, a stoneware pour-over set and a wabi-sabi bowl. The bowl arrived chipped, and he wants an update on his ticket. Sharing a home with Jessica does not give him access to her case.",
    imageUrl: "/products/story-makers.png",
    imageAlt: "A freshly thrown charcoal stoneware bowl on a potter's wheel against a white plaster wall",
  },
  {
    id: "field-note-jessica",
    who: "Jessica, a returning customer",
    title: "On being made whole.",
    body: "Jessica's sage waffle robe and reed diffuser were received back at the store. She paid $64 and $36, making a $100 credit request. Nadia must approve the request before a credit can be issued; asking again must not issue it twice.",
    imageUrl: "/products/house-waffle-bath-robe-sage.png",
    imageAlt: "A sage waffle-weave cotton bath robe hanging on a hook in a pale bathroom",
  },
];

export const ABOUT_BRIEF = {
  EYEBROW: "About",
  IMAGE: "/products/hero-about.png",
  IMAGE_ALT:
    "A leather weekender, folded linen, two charcoal stoneware cups and a stoneware vase with an olive sprig on an oak shelf against a white wall",
  TITLE_LINES: ["A store that", "shows its work."],
  LABEL: "Pellier + Pellier Operator",
  PARAGRAPHS: [
    "Pellier sells natural materials: linen for travel, stoneware for the table, leather that wears in. Ask in your own words. Answers come from Aurora: the catalog, live stock and your own orders. Anything that moves money goes to a person.",
  ],
  STACK: [
    "Aurora PostgreSQL",
    "pgvector",
    "Amazon Bedrock",
    "AgentCore",
    "Strands Agents",
    "Claude",
    "Cohere Embed v4",
    "Cohere Rerank 3.5",
    "Cedar",
  ],
  COLOPHON:
    "Built so the shopper, the operator and the auditor see the same answer.",
} as const;

// Footer \u2014 two live columns + a brand + a bottom strip.
//
// Earlier iterations carried four product/editorial columns with a
// dozen links, a newsletter form, and a bottom strip. Every one of
// those links was a stub. Replaced with three columns pointing at
// routes that actually exist: Explore (the three real storefront
// routes) and Storyboard (editorial entry).
// Fewer promises, every promise kept.
export const FOOTER = {
  BRAND: {
    TAGLINE: "Well-made everyday pieces for travel, gifts, and home.",
  },
  EXPLORE: {
    HEADING: "Explore",
    ITEMS: [
      { label: "Shop", href: "/#shop" },
      { label: "Stories", href: "/storyboard" },
      { label: "About", href: "/about" },
    ],
  },
  STORYBOARD: {
    HEADING: "Stories",
    COPY: "Field notes from a slower kind of shopping.",
    CTA_LABEL: "Read the stories",
    CTA_HREF: "/storyboard",
  },
  /** Stated outright rather than implied, because a storefront that looks
   * this finished invites the assumption that it transacts. */
  DISCLAIMER:
    "Nothing here charges a card. Products, prices, reviews, and availability are synthetic data built for this workshop. AI-generated imagery is for illustrative purposes only.",
  BOTTOM_STRIP: {
    COPYRIGHT: "\u00a9 Pellier",
    /** The repository is MIT, explicitly NOT MIT-0. Formal individual
     * attribution remains in NOTICE; the storefront credits the team and
     * links to the source. Keep this in step with LICENSE and NOTICE. */
    RIGHTS: "\u00a9 2026 Amazon Web Services",
    LICENSE: "Sample code under the MIT License",
    ATTRIBUTION: "Built with the AWS Database Specialists team",
    GITHUB_URL:
      "https://github.com/aws-samples/sample-pellier-agentic-search-apg/tree/governed",
    GITHUB_LABEL: "View the source on GitHub",
  },
} as const;

// Command pill (Requirement 1.11.1)
export const COMMAND_PILL = {
  LABEL: "Ask Pellier",
  KEY_CAP_MAC: "\u2318K",
  KEY_CAP_WIN: "Ctrl K",
} as const;

// Auth modal (storefront.md "Auth modal" section, Requirement 2.6.6)
export const AUTH_MODAL = {
  HEADER: "Welcome to Pellier",
  SUBHEADER: "Sign in for a storefront built for you",
  EYEBROW: "PERSONALIZED VISIONS",
  ITALIC_HEADLINE: "Let Pellier find the right pieces.",
  BUTTON_EMAIL: "Continue with workshop account",
  DISCLAIMER: "Use the username and password provided in your workshop workspace.",
  FOOTER: "Sign-in with Amazon Cognito",
} as const;

/**
 * The dedicated sign-in page and the hosted sign-in it can link to. The link
 * shows only where the server says a hosted sign-in can finish.
 */
export const HOSTED_SIGN_IN = {
  /**
   * Why a hosted sign-in came back to the sign-in page, keyed by the
   * server's `?error=` code. A code not listed here shows nothing.
   */
  RETURNED: {
    auth_not_configured:
      "Another sign-in method is not set up here, so sign in with your username and password.",
    invalid_state: "That sign-in expired before it finished, so start it again.",
    auth_failed: "That sign-in did not finish, so try again or use your username and password.",
    auth_unavailable: "Sign-in is not responding right now, so try again in a moment.",
  } as Readonly<Record<string, string>>,
  /** An account that needs the hosted verification step, where there is none. */
  VERIFICATION_UNAVAILABLE:
    "Your account needs an extra verification step that is not set up here, so you are not signed in.",
  /** Password sign-in refused, where there is no other method to offer. */
  PASSWORD_UNAVAILABLE:
    "Password sign-in is not available for this account here, and no other method is set up.",
} as const;

// Error copy (design.md "Error Handling" table). Machine codes are colocated
// for grep-ability; the scanner still treats them as regular string values.
export const ERRORS = {
  AGENT_TIMEOUT: "Taking a moment. Try again?",
  DB_UNAVAILABLE: "I can't reach the catalog right now.",
  AUTH_INTERRUPTED: "Something interrupted the sign-in. Try again.",
  EMPTY_SEARCH_RESULT: "Nothing yet. Try a different wording.",
  SILENT_REFRESH_SAY: "",
  SEARCH_FALLBACK_LOADING: "Pellier is thinking...",
} as const;

export const CHAT_FAILURES = {
  policy_denied: {
    eyebrow: "Protected action",
    title: "That action is not available.",
    body: "A storefront rule kept your account and inventory unchanged. Adjust the request or choose another option.",
  },
  authentication_required: {
    eyebrow: "Session refresh",
    title: "Sign in again to continue.",
    body: "Your conversation is saved. Refresh your session, then retry this request.",
  },
  access_not_permitted: {
    eyebrow: "Request turned away",
    title: "That request was not let through.",
    body: "You are still signed in, but this request was turned away. Try again, or choose the shopper again in Ask Pellier.",
  },
  rate_limited: {
    eyebrow: "High demand",
    title: "Pellier needs a brief moment.",
    body: "Your conversation is saved. Try the request again in a few seconds.",
  },
  request_timeout: {
    eyebrow: "Request paused",
    title: "This took longer than expected.",
    body: "Nothing was changed. Try again, or narrow the request for a faster answer.",
  },
  service_unavailable: {
    eyebrow: "Temporarily unavailable",
    title: "Pellier cannot complete this request yet.",
    body: "Your conversation is saved. Try again in a moment without starting over.",
  },
  invalid_request: {
    eyebrow: "Request needs detail",
    title: "Pellier needs a different wording.",
    body: "Adjust the request and send it again. Your earlier conversation will stay in place.",
  },
  stream_interrupted: {
    eyebrow: "Response interrupted",
    title: "The reply ended before it was complete.",
    body: "Your conversation is saved. Retry the request to receive a complete answer.",
  },
  network_error: {
    eyebrow: "Connection interrupted",
    title: "Pellier cannot reach the catalog right now.",
    body: "Your conversation is saved. Check the connection and try this request again.",
  },
  request_failed: {
    eyebrow: "Request paused",
    title: "Pellier could not complete that request.",
    body: "Try again, or adjust the wording while keeping the rest of the conversation.",
  },
  TRY_AGAIN: "Try again",
  EDIT_REQUEST: "Edit request",
  SIGN_IN_AGAIN: "Sign in again",
  SIGNING_IN_AGAIN: "Signing in again",
  SIGN_IN_AGAIN_WAIT: "Sign in again once the current reply finishes.",
  SIGN_IN_AGAIN_FAILED: "Pellier could not sign you in again. Try again in a moment.",
} as const;

export const CHAT_TRUST = {
  MATCH_DETAILS: "Match details",
  TURN_RECEIPT: "Turn receipt",
  TRACE_REFERENCE: "Trace reference",
  /** The stream finished. Says nothing about evidence. */
  RESPONSE_COMPLETE: "Response complete",
  /** Every required evidence-sufficiency check for the turn is satisfied. */
  EVIDENCE_RECORDED: "Evidence recorded",
  /**
   * The ledger was read and at least one required check is not satisfied.
   *
   * Distinct from showing nothing, which is what "we have not looked" looks
   * like. A refuted or incomplete ledger that renders identically to an
   * unchecked one is the same conflation the sufficiency states exist to
   * prevent, one surface further out.
   */
  EVIDENCE_INCOMPLETE: "Evidence incomplete",
  COPY_REFERENCE: "Copy turn reference",
  COPY_TRACE_REFERENCE: "Copy trace reference",
  COPIED_REFERENCE: "Reference copied",
} as const;

/**
 * Choosing a shopper is a sign-in with their demo account. A workshop
 * convenience, not a production pattern: the server performs a real Cognito
 * sign-in for the four demo shoppers only. Staff never appear here.
 */
export const SHOPPER = {
  CHOOSE: "Choose a shopper",
  /** The signed-in chip's accessible name, where a phone shows only the avatar. */
  signedInAs: (name: string): string => `Signed in as ${name}`,
  SIGN_OUT: "Sign out",
  /** The banner over an open conversation: whose edit this is. */
  edit: (displayName: string): string => `${displayName}'s edit`,
} as const;

/** The status lines under the chat header, each from its own source. */
export const STATUS_LINES = {
  VERIFIED_IDENTITY: "Signed in as",
  NOT_SIGNED_IN: "Not signed in",
  EXECUTION_PATH: "Execution path",
  EXECUTION_UNKNOWN: "Unknown until the first turn",
  /** The session label when the shopper chooser signed the shopper in. */
  WORKSHOP_SESSION: "Workshop sign-in (demo shoppers)",
} as const;

/**
 * The verified principal a turn ran as, for the Builder view. From the
 * server's `turn_start`, never from the shopper chosen on screen.
 */
export const TURN_PRINCIPAL = {
  WORKSHOP: "Workshop sign-in",
  SIGNED_IN: "Signed in",
  NOT_SIGNED_IN: "Not signed in",
  NO_CUSTOMER: "no customer account",
} as const;

export const ERROR_CODES = {
  AGENT_TIMEOUT: "agent_timeout",
  AUTH_FAILED: "auth_failed",
  INVALID_STATE: "invalid_state",
  INVALID_PREFERENCES: "invalid_preferences",
  UNAVAILABLE: "unavailable",
  DB_UNAVAILABLE: "db_unavailable",
} as const;
