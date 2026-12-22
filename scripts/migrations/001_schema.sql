-- Pellier's whole database: one schema, ten tables and the roles that use them.
--
-- Read it top to bottom. The store's data comes first (catalog, stock,
-- customers, orders, policies, tickets), then the governed credit path
-- (approvals, store credits), then the two evidence tables (tool_audit,
-- retrieval_receipts), then who may read what (the roles, their grants and
-- row-level security).
--
-- Applied once, to an empty database, by scripts/setup/database-setup.sh.
-- The seed follows: scripts/seed_pellier_catalog.py loads the 50000 products,
-- then scripts/migrations/002_seed.sql loads everything else. A reset drops
-- the schema and runs the same three steps, so a reset database is a fresh one.

\set ON_ERROR_STOP on

CREATE EXTENSION IF NOT EXISTS vector;   -- embeddings: Cohere Embed v4, 1024 numbers
CREATE EXTENSION IF NOT EXISTS pg_trgm;  -- fast "name contains" lookups
CREATE EXTENSION IF NOT EXISTS pg_stat_statements WITH SCHEMA public;  -- the workload, by role

-- pgAudit: the database's own record of every write to pellier.store_credits (the grant
-- to rds_pgaudit in section 11 chooses the table). The cluster loads the library at start,
-- from its parameter group; without it the extension cannot be created, so the database is
-- built without it, with a warning, and the credit trace says audit is off. In public, so
-- a schema rebuild keeps it.
DO $pgaudit$
BEGIN
    CREATE EXTENSION IF NOT EXISTS pgaudit WITH SCHEMA public;
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'pgAudit is off (%). Writes to pellier.store_credits are not audited; '
                  'the database stack''s parameter group loads the library on a new cluster.',
                  SQLERRM;
END $pgaudit$;

CREATE SCHEMA pellier;


-- ===========================================================================
-- 1. The catalog: 50000 products
-- ===========================================================================
-- "productId" keeps the camelCase name the API returns; product_id is the
-- same value for SQL you type by hand. persona_id groups a product into a
-- storefront edit (marco, anna, theo, house, fresh, signature) and
-- storefront_rank orders that edit's grid.

CREATE TABLE pellier.product_catalog (
    "productId"     text PRIMARY KEY,
    product_id      text GENERATED ALWAYS AS ("productId") STORED UNIQUE,
    name            text NOT NULL,
    brand           text NOT NULL,
    color           text,
    price           numeric(10,2) NOT NULL,
    description     text,
    category        text,                     -- the store department
    tags            jsonb NOT NULL DEFAULT '[]',
    materials       jsonb NOT NULL DEFAULT '[]',
    rating          numeric(3,2) NOT NULL DEFAULT 0,
    reviews         integer NOT NULL DEFAULT 0,
    "imgUrl"        text,
    badge           text,
    tier            integer NOT NULL DEFAULT 1,
    quantity        integer NOT NULL DEFAULT 0,  -- units across all warehouses
    embedding       vector(1024),
    persona_id      text,
    storefront_rank smallint,
    -- Full-text search: name and brand weigh most, the description least.
    description_tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('english', coalesce(name, '')), 'A')
     || setweight(to_tsvector('english', coalesce(brand, '')), 'A')
     || setweight(to_tsvector('english', coalesce(category, '')), 'B')
     || setweight(to_tsvector('english', coalesce(color, '')), 'B')
     || setweight(to_tsvector('english',
            coalesce(jsonb_path_query_array(tags, '$[*]')::text, '')), 'C')
     || setweight(to_tsvector('english', coalesce(description, '')), 'D')
    ) STORED,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

-- Vector search: HNSW on cosine distance, pgvector's default build settings.
CREATE INDEX product_catalog_embedding_hnsw ON pellier.product_catalog
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64);
-- When the planner uses this index, pgvector filters the rows the graph returns.
-- With iterative scan off, a selective WHERE can leave fewer rows than the LIMIT;
-- strict_order keeps walking the graph toward the LIMIT, subject to scan and
-- memory bounds, and orders the returned candidates by distance for RRF. It is
-- the default for every new session in this database: the app's pool, the
-- Gateway Lambda's RDS Data API calls and psql. A user that does not own the
-- database sets it for itself. workshop/lab-1-index.sql shows both behaviors on
-- this catalog.
--
-- Shoppers see only the 1,000 photographed products: VISIBLE_CATALOG_SQL in
-- pellier/backend/services/store_tools.py, about 2% of the rows. Through the
-- index above, that filter discards most of what the graph returns, so a search
-- with a department or price limit can come back short or miss closer products.
-- This partial index holds only the photographed rows. PostgreSQL uses it only
-- when it can prove the query's WHERE implies the index predicate, so the app's
-- queries repeat the predicate exactly.
CREATE INDEX product_catalog_visible_hnsw ON pellier.product_catalog
    USING hnsw (embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)
    WHERE NULLIF(btrim("imgUrl"), '') IS NOT NULL;
DO $iterative_scan$
BEGIN
    -- Load pgvector in this session, so hnsw.iterative_scan is a known setting a
    -- database owner (or the role itself) may set without superuser rights.
    PERFORM '[1]'::vector;
    EXECUTE format('ALTER DATABASE %I SET hnsw.iterative_scan = %L',
                   current_database(), 'strict_order');
EXCEPTION WHEN insufficient_privilege THEN
    EXECUTE format('ALTER ROLE %I SET hnsw.iterative_scan = %L', current_user, 'strict_order');
    RAISE WARNING '% does not own database %; hnsw.iterative_scan = strict_order is set for % only',
        current_user, current_database(), current_user;
END
$iterative_scan$;
-- Keyword search: the full-text column above.
CREATE INDEX product_catalog_description_tsv_gin ON pellier.product_catalog
    USING gin (description_tsv);
-- "Name contains" and "department contains" lookups (check_stock, browse_department).
CREATE INDEX product_catalog_name_trgm ON pellier.product_catalog
    USING gin (lower(name) gin_trgm_ops);
CREATE INDEX product_catalog_category_trgm ON pellier.product_catalog
    USING gin (lower(category) gin_trgm_ops);
CREATE INDEX product_catalog_storefront_edit ON pellier.product_catalog
    (persona_id, storefront_rank) WHERE storefront_rank IS NOT NULL;

CREATE FUNCTION pellier.set_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

CREATE TRIGGER product_catalog_set_updated_at
    BEFORE UPDATE ON pellier.product_catalog
    FOR EACH ROW EXECUTE FUNCTION pellier.set_updated_at();


-- ===========================================================================
-- 2. Stock: one row per product per warehouse
-- ===========================================================================
-- Three warehouses, so 150000 rows. A warehouse's name, city and ship window
-- sit on every row, which is all check_stock needs from one SELECT.

CREATE TABLE pellier.warehouse_inventory (
    product_id      text NOT NULL REFERENCES pellier.product_catalog ("productId"),
    warehouse_code  text NOT NULL,           -- BK-01, ATX-02, PDX-01
    warehouse_name  text NOT NULL,           -- Brooklyn, Austin, Portland
    city            text NOT NULL,           -- Brooklyn, NY
    ship_window_min integer NOT NULL,        -- business days, low end
    ship_window_max integer NOT NULL,        -- business days, high end
    quantity        integer NOT NULL DEFAULT 0 CHECK (quantity >= 0),
    PRIMARY KEY (product_id, warehouse_code),
    CHECK (ship_window_min >= 0 AND ship_window_max >= ship_window_min)
);

-- check_stock, as shipped: the one implementation both rails call (store_tools.py
-- runs SELECT * FROM pellier.check_stock(name) in process and in the Gateway
-- Lambda). Task 2B's SQL file, workshop/lab-2-check-stock.sql, replaces it; this
-- statement is byte-identical to that file's starter, so a fresh or reset
-- database ships the same function the participant starts from. As shipped, a piece
-- Pellier does not carry returns one row with 0 units.
-- === SHIPPED STATE - Lab 2 check_stock: START ===
CREATE OR REPLACE FUNCTION pellier.check_stock(product_query text)
RETURNS TABLE (product_id text, name text, brand text, color text, price numeric,
               total_units integer, warehouses jsonb)
LANGUAGE plpgsql STABLE
AS $check_stock$
#variable_conflict use_column
DECLARE
    matched text[];
    piece pellier.product_catalog%ROWTYPE;
BEGIN
    -- The pieces whose name holds every word asked for, best rated first, at most
    -- five, or the piece named in full. The shopper's %, _ and \ match only themselves.
    SELECT coalesce(array_agg(hit."productId") FILTER (WHERE hit.in_full),
               array_agg(hit."productId" ORDER BY hit.rating DESC, hit."productId")) INTO matched
      FROM (SELECT p."productId", p.rating, lower(p.name) = lower(btrim(product_query)) AS in_full
              FROM pellier.product_catalog p
             WHERE regexp_replace(product_query, '[[:space:]]', '', 'g') <> ''
               AND NULLIF(btrim(p."imgUrl"), '') IS NOT NULL
               AND NOT EXISTS (
                   SELECT 1
                     FROM regexp_split_to_table(lower(product_query), '[[:space:]]+') AS word
                    WHERE lower(p.name) NOT LIKE '%' || replace(replace(replace(word,
                              chr(92), chr(92) || chr(92)), '%', chr(92) || '%'),
                              '_', chr(92) || '_') || '%' ESCAPE chr(92))
             ORDER BY in_full DESC, p.rating DESC, p."productId"
             LIMIT 5) AS hit;

    -- Several pieces match: one row each and no count, so the agent asks which.
    IF cardinality(matched) > 1 THEN
        RETURN QUERY
            SELECT p."productId", p.name, p.brand, p.color, p.price,
                   NULL::integer, NULL::jsonb
              FROM unnest(matched) WITH ORDINALITY AS m(id, ord)
              JOIN pellier.product_catalog p ON p."productId" = m.id
             ORDER BY m.ord;
        RETURN;
    END IF;

    SELECT * INTO piece FROM pellier.product_catalog p WHERE p."productId" = matched[1];

    -- === WORKSHOP - Stock check - not carried: START ===
    -- Task 2B: what should a piece Pellier does not carry return?
    -- === WORKSHOP - Stock check - not carried: END ===

    -- One piece: its units at each warehouse, and their total.
    RETURN QUERY
        SELECT piece."productId", piece.name, piece.brand, piece.color, piece.price,
               coalesce(sum(w.quantity), 0)::integer,
               coalesce(jsonb_agg(jsonb_build_object(
                            'warehouse_code', w.warehouse_code,
                            'warehouse_name', w.warehouse_name,
                            'city', w.city,
                            'ship_window_min', w.ship_window_min,
                            'ship_window_max', w.ship_window_max,
                            'quantity', w.quantity)
                        ORDER BY w.quantity DESC, w.warehouse_code), '[]'::jsonb)
          FROM pellier.warehouse_inventory w
         WHERE w.product_id = piece."productId";
END
$check_stock$;
-- === SHIPPED STATE - Lab 2 check_stock: END ===


-- ===========================================================================
-- 3. Customers: Anna, Marco, Theo and Jessica
-- ===========================================================================
-- cognito_username is the sign-in name, in lowercase. It ties a verified
-- token to its customer, and row-level security (section 11) reads it. It is
-- never empty, so a session that names no one (an empty name) matches no
-- customer.

CREATE TABLE pellier.customers (
    id                  text PRIMARY KEY CHECK (id ~ '^CUST-[A-Z]+$'),
    name                text NOT NULL,
    cognito_username    text NOT NULL UNIQUE CHECK (cognito_username ~ '^[a-z0-9._-]+$'),
    preferences_summary text
);


-- ===========================================================================
-- 4. Orders, each with where it shipped and whether it came back
-- ===========================================================================
-- return_status is NULL until the customer sends the item back:
--   requested  the customer asked to return it
--   received   it came back; staff may credit it
--   refunded   it came back and was paid back to the card, so it is not credited
-- store_credit_id names the one store credit that covers a received return
-- (section 8 adds the reference once store_credits exists).

CREATE TABLE pellier.orders (
    id                bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    customer_id       text NOT NULL REFERENCES pellier.customers (id),
    product_id        text NOT NULL REFERENCES pellier.product_catalog ("productId"),
    quantity          integer NOT NULL DEFAULT 1 CHECK (quantity > 0),
    -- the order row's line total (already covers quantity), not a unit price
    amount_paid_cents integer NOT NULL CHECK (amount_paid_cents >= 0),
    currency          char(3) NOT NULL DEFAULT 'USD',
    ship_to           text NOT NULL,
    placed_at         timestamptz NOT NULL DEFAULT now(),
    return_status     text CHECK (return_status IN ('requested', 'received', 'refunded')),
    store_credit_id   bigint
);

CREATE INDEX orders_customer ON pellier.orders (customer_id, placed_at DESC);


-- ===========================================================================
-- 5. Return policies, one per store department
-- ===========================================================================

CREATE TABLE pellier.return_policies (
    category_name      text PRIMARY KEY,     -- a department, or 'default'
    return_window_days integer NOT NULL,
    conditions         text NOT NULL,
    refund_method      text NOT NULL
);


-- ===========================================================================
-- 6. Support tickets
-- ===========================================================================

CREATE TABLE pellier.support_tickets (
    ticket_id   text PRIMARY KEY,            -- TKT-2026-5021
    customer_id text NOT NULL REFERENCES pellier.customers (id),
    subject     text NOT NULL,
    status      text NOT NULL CHECK (status IN ('open', 'pending', 'resolved', 'closed')),
    channel     text NOT NULL DEFAULT 'email',
    last_note   text,
    opened_at   timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz,
    -- A resolved or closed ticket says when; an open one does not.
    CHECK ((status IN ('resolved', 'closed')) = (resolved_at IS NOT NULL))
);

CREATE INDEX support_tickets_customer ON pellier.support_tickets (customer_id, opened_at DESC);


-- ===========================================================================
-- 7. Approvals: what a person decides
-- ===========================================================================
-- Two kinds of row:
--
--   store_credit_request  a shopper asked for credit in chat. It names no
--                         amount, so nobody can approve it. It is open until
--                         staff investigate the case, then answered.
--   give_store_credit     the exact credit the Operator's Advisor proposed:
--                         args holds customer_id, amount_cents and reason,
--                         action_hash fingerprints them, and order_ids lists
--                         the returned orders it covers. Nadia approves or
--                         declines it.
--
-- The lineage reads down one table: a request's source_turn_id is the shopper's
-- turn, answered_turn_id the investigation, answered_by_review_id the credit
-- review that investigation opened, and that review's execution_turn_id the
-- run that wrote the credit.
--
-- last_attempt is the desk's record of the last time a person ran the
-- approved credit, overwritten on each attempt. Only an allowed or denied
-- attempt on the Gateway rail is an answer from the Gateway:
--   outcome          allowed, denied, refused (the desk sent nothing) or failed
--   at               when the answer came back
--   idempotency_key  the review's write key
--   rail, policy     where it ran and the policy reading at the time
--   engine_mode, matching_forbids, policy_engine_id, policy_digest
--                    the engine's attribution, when it could be read
--   detail           the Gateway's words for a denial, the error for a
--                    failure, or what was missing for a refusal
-- It is a record of the answer, not proof that anything ran: tool_audit holds
-- what ran, and store_credits what was paid.
--
-- attempts is the desk's record kept in order: one entry per terminal answer
-- to a person's Execute or Replay (allowed, denied, refused or failed),
-- appended in the statement that overwrites last_attempt, so a denial
-- survives the allowed attempt that follows it. An entry has last_attempt's
-- fields plus, when a result came back, replay (the write had already applied
-- under the key, so the call applied nothing) and credit_id. The "started"
-- entry is never appended, and the Lab 4A check's probe overwrites only
-- last_attempt. It is a record, not proof: tool_audit and store_credits are.

CREATE TABLE pellier.approvals (
    id                bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    customer_id       text NOT NULL REFERENCES pellier.customers (id),
    tool              text NOT NULL CHECK (tool IN ('give_store_credit', 'store_credit_request')),
    status            text NOT NULL,
    args              jsonb NOT NULL DEFAULT '{}',
    action_hash       text,
    order_ids         bigint[] NOT NULL DEFAULT '{}',
    issue             text,                  -- what the case is about, shown to staff
    recommendation    jsonb,                 -- the Advisor's rationale and items, for the desk
    source_turn_id    text,
    requested_by_sub  text,                  -- the verified subject that asked, if any
    requester_kind    text NOT NULL DEFAULT 'unverified'
                      CHECK (requester_kind IN ('shopper', 'operator', 'unverified')),
    requested_at      timestamptz NOT NULL DEFAULT now(),
    decided_by        text,                  -- the staff member's verified subject
    decided_by_name   text,                  -- and their username, for the record
    decided_at        timestamptz,
    execution_turn_id text,                  -- set once, when the approved credit first runs
    last_attempt      jsonb,                 -- the desk's last execute attempt and its answer
    attempts          jsonb NOT NULL DEFAULT '[]', -- each Execute or Replay answer, in order
    answered_turn_id  text,
    answered_by_review_id bigint REFERENCES pellier.approvals (id),

    CONSTRAINT approvals_status_by_kind CHECK (
           (tool = 'give_store_credit'    AND status IN ('pending', 'approved', 'rejected'))
        OR (tool = 'store_credit_request' AND status IN ('open', 'answered'))),
    -- A decision names who decided and when; nothing else carries one.
    CONSTRAINT approvals_decision_recorded CHECK (CASE
        WHEN status IN ('approved', 'rejected') THEN decided_by IS NOT NULL AND decided_at IS NOT NULL
        ELSE decided_by IS NULL AND decided_at IS NULL END),
    CONSTRAINT approvals_runs_only_when_approved CHECK (
        execution_turn_id IS NULL OR status = 'approved'),
    CONSTRAINT approvals_answer_recorded CHECK (
        (status = 'answered') = (answered_turn_id IS NOT NULL))
);

-- One live review per exact credit: a second proposal of the same credit
-- resolves to the first instead of opening a second card. The key is the
-- terms (customer, amount, reason), not the orders, so two live reviews with
-- different terms can cover the same order. The Advisor does not propose
-- one, and if a person approved both, give_store_credit's order check pays
-- only the first: an order holds one store_credit_id.
CREATE UNIQUE INDEX approvals_one_live_review ON pellier.approvals (customer_id, tool, action_hash)
    WHERE status IN ('pending', 'approved');
-- One open credit request per customer.
CREATE UNIQUE INDEX approvals_one_open_request ON pellier.approvals (customer_id)
    WHERE tool = 'store_credit_request' AND status = 'open';


-- ===========================================================================
-- 8. Store credits: money given back, one row per approved review
-- ===========================================================================
-- Positive whole cents up to $500. That ceiling is a safety check on any
-- credit. The $100 authorization limit is Lab 4's Cedar policy, a separate
-- control, so a $100.01 credit is valid here and only the policy refuses it.

CREATE TABLE pellier.store_credits (
    credit_id       bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    approval_id     bigint NOT NULL UNIQUE REFERENCES pellier.approvals (id),
    customer_id     text NOT NULL REFERENCES pellier.customers (id),
    amount_cents    integer NOT NULL CHECK (amount_cents BETWEEN 1 AND 50000),
    currency        text NOT NULL DEFAULT 'USD',
    reason          text NOT NULL,
    issued_by       text,
    idempotency_key text NOT NULL UNIQUE,
    created_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX store_credits_customer ON pellier.store_credits (customer_id, created_at DESC);

-- An order holds at most one credit id, so no order can be credited twice.
ALTER TABLE pellier.orders
    ADD CONSTRAINT orders_store_credit_id_fkey
    FOREIGN KEY (store_credit_id) REFERENCES pellier.store_credits (credit_id);

-- The only way a credit is written. It refuses, with a readable status, any
-- credit a person did not approve exactly, and any order already credited.
-- The rules live here rather than in the application, so every caller is held
-- to them: the Operator desk, the Gateway Lambda, and anyone typing SQL.
--
-- The write key is the approved review's own:
--   operator-review:<review id>:<first 32 characters of its action_hash>
-- Retrying that key returns the first credit instead of writing a second.
CREATE FUNCTION pellier.give_store_credit(
    p_idempotency_key text,
    p_customer_id     text,
    p_amount_cents    integer,
    p_reason          text,
    p_issued_by       text DEFAULT NULL
) RETURNS jsonb
LANGUAGE plpgsql AS $$
DECLARE
    v_key      text := btrim(coalesce(p_idempotency_key, ''));
    v_reason   text := btrim(coalesce(p_reason, ''));
    v_args     jsonb;
    v_existing pellier.store_credits%ROWTYPE;
    v_review   pellier.approvals%ROWTYPE;
    v_orders   bigint[];
    v_credit   bigint;
    v_replay   boolean := false;
BEGIN
    IF v_key = '' THEN
        RETURN jsonb_build_object('status', 'error', 'message', 'idempotency_key is required.');
    END IF;
    IF p_amount_cents IS NULL OR p_amount_cents <= 0 THEN
        RETURN jsonb_build_object('status', 'error', 'message', 'Credit amount must be positive.');
    END IF;
    IF p_amount_cents > 50000 THEN
        RETURN jsonb_build_object('status', 'policy_blocked', 'message',
            format('Credit of $%s exceeds the $500.00 safety ceiling.',
                   to_char(p_amount_cents / 100.0, 'FM999999.00')));
    END IF;
    IF v_reason = '' THEN
        RETURN jsonb_build_object('status', 'error', 'message', 'A reason is required for a credit.');
    END IF;
    v_args := jsonb_build_object('customer_id', p_customer_id,
                                 'amount_cents', p_amount_cents, 'reason', v_reason);

    -- Lock this customer's approved reviews, so a concurrent retry of the same
    -- key waits for the first write and then finds it.
    PERFORM 1 FROM pellier.approvals
     WHERE customer_id = p_customer_id AND tool = 'give_store_credit' AND status = 'approved'
       FOR UPDATE;

    SELECT * INTO v_existing FROM pellier.store_credits WHERE idempotency_key = v_key;
    IF FOUND THEN
        -- 1. A retry of a key already used returns the first credit.
        IF jsonb_build_object('customer_id', v_existing.customer_id,
                              'amount_cents', v_existing.amount_cents,
                              'reason', v_existing.reason) <> v_args THEN
            RETURN jsonb_build_object('status', 'idempotency_conflict', 'message',
                'Idempotency key was already used with different arguments.');
        END IF;
        v_credit := v_existing.credit_id;
        v_replay := true;
    ELSE
        -- 2. A person approved exactly this credit, and this is that review's key.
        IF NOT EXISTS (SELECT 1 FROM pellier.approvals
                        WHERE customer_id = p_customer_id AND tool = 'give_store_credit'
                          AND status = 'approved') THEN
            RETURN jsonb_build_object('status', 'approval_required', 'denied_by', 'approval_guard',
                'message', format('No confirmed review approves a store credit for %s. '
                                  'A person approves the exact credit before it is written.',
                                  p_customer_id));
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pellier.approvals
                        WHERE customer_id = p_customer_id AND tool = 'give_store_credit'
                          AND status = 'approved' AND args = v_args) THEN
            RETURN jsonb_build_object('status', 'approval_mismatch', 'denied_by', 'approval_guard',
                'message', format('The confirmed review for %s approves different arguments. '
                                  'Amount, reason and customer must match the approval exactly.',
                                  p_customer_id));
        END IF;
        SELECT * INTO v_review FROM pellier.approvals
         WHERE customer_id = p_customer_id AND tool = 'give_store_credit'
           AND status = 'approved' AND args = v_args
           AND v_key = 'operator-review:' || id || ':' || left(action_hash, 32);
        IF NOT FOUND THEN
            RETURN jsonb_build_object('status', 'approval_key_mismatch', 'denied_by', 'approval_guard',
                'message', format('The confirmed review for %s approves these arguments under '
                                  'its own write key only. One approval admits one credit, and '
                                  'this key is not that review''s key.', p_customer_id));
        END IF;

        -- 3. Every order the review covers is this customer's, came back, and
        --    holds no credit yet.
        PERFORM 1 FROM pellier.orders WHERE id = ANY (v_review.order_ids) FOR UPDATE;
        SELECT array_agg(id ORDER BY id) INTO v_orders FROM pellier.orders
         WHERE id = ANY (v_review.order_ids) AND customer_id = p_customer_id
           AND return_status = 'received' AND store_credit_id IS NULL;
        IF cardinality(v_review.order_ids) = 0
           OR coalesce(cardinality(v_orders), 0) <> cardinality(v_review.order_ids) THEN
            RETURN jsonb_build_object('status', 'not_creditable', 'denied_by', 'order_guard',
                'message', 'A credit covers received returns that no other credit covers, '
                           'and this review names an order that is not one.',
                'order_ids', to_jsonb(v_review.order_ids));
        END IF;

        INSERT INTO pellier.store_credits
               (approval_id, customer_id, amount_cents, reason, issued_by, idempotency_key)
        VALUES (v_review.id, p_customer_id, p_amount_cents, v_reason,
                nullif(btrim(coalesce(p_issued_by, '')), ''), v_key)
        RETURNING credit_id INTO v_credit;
        UPDATE pellier.orders SET store_credit_id = v_credit WHERE id = ANY (v_orders);
    END IF;

    RETURN (
        SELECT jsonb_build_object(
            'status', 'success',
            'credit_id', c.credit_id,
            'review_id', c.approval_id,
            'customer_id', c.customer_id,
            'customer_name', cu.name,
            'amount_cents', c.amount_cents,
            'amount', to_char(c.amount_cents / 100.0, 'FM999999.00'),
            'balance_cents', (SELECT sum(amount_cents) FROM pellier.store_credits
                               WHERE customer_id = c.customer_id),
            'reason', c.reason,
            'issued_by', c.issued_by,
            'order_ids', (SELECT coalesce(jsonb_agg(o.id ORDER BY o.id), '[]')
                            FROM pellier.orders o WHERE o.store_credit_id = c.credit_id),
            'idempotent_replay', v_replay)
          FROM pellier.store_credits c
          JOIN pellier.customers cu ON cu.id = c.customer_id
         WHERE c.credit_id = v_credit);
END $$;

-- The same rules hold for any other insert, the owner's included. A credit row
-- belongs to an approved credit review with exactly its terms, carries that
-- review's own key, and covers received returns that no other credit covers.
-- give_store_credit checks all of this first so it can answer with a
-- readable status; this trigger refuses any insert that gets past it. It is a
-- BEFORE INSERT trigger: it covers how a credit row is written, not a later
-- UPDATE or DELETE of one, which nothing in Pellier issues.
CREATE FUNCTION pellier.store_credits_require_approval() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_review pellier.approvals%ROWTYPE;
BEGIN
    SELECT * INTO v_review FROM pellier.approvals WHERE id = NEW.approval_id;
    IF NOT FOUND
       OR v_review.tool IS DISTINCT FROM 'give_store_credit'
       OR v_review.status IS DISTINCT FROM 'approved'
       OR v_review.customer_id IS DISTINCT FROM NEW.customer_id
       OR v_review.args IS DISTINCT FROM jsonb_build_object(
              'customer_id', NEW.customer_id, 'amount_cents', NEW.amount_cents,
              'reason', NEW.reason)
       OR NEW.idempotency_key IS DISTINCT FROM
              'operator-review:' || v_review.id || ':' || left(v_review.action_hash, 32) THEN
        RAISE EXCEPTION 'store credit for % is not the credit an approved review names, under its key',
                        NEW.customer_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'store_credits_require_approval';
    END IF;
    IF cardinality(v_review.order_ids) = 0 OR EXISTS (
           SELECT 1 FROM unnest(v_review.order_ids) AS covered (order_id)
             LEFT JOIN pellier.orders o ON o.id = covered.order_id
            WHERE o.id IS NULL
               OR o.customer_id IS DISTINCT FROM NEW.customer_id
               OR o.return_status IS DISTINCT FROM 'received'
               OR o.store_credit_id IS NOT NULL) THEN
        RAISE EXCEPTION 'store credit for % covers an order that is not an uncredited received return',
                        NEW.customer_id
            USING ERRCODE = 'check_violation', CONSTRAINT = 'store_credits_require_approval';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER store_credits_require_approval
    BEFORE INSERT ON pellier.store_credits
    FOR EACH ROW EXECUTE FUNCTION pellier.store_credits_require_approval();


-- ===========================================================================
-- 9. tool_audit: one row per tool call that ran
-- ===========================================================================
-- A row is written when a tool runs, and completed once with its result and
-- latency. After that it never changes, and no row is ever deleted. A call
-- Cedar denies never runs, so it leaves no row: the absence is the proof.
-- build_fingerprint names the application build that made the call.

CREATE TABLE pellier.tool_audit (
    audit_id          bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    session_id        text NOT NULL,         -- the turn id for an agent's call
    tool              text NOT NULL,
    caller            text NOT NULL,         -- the agent, 'gateway', or the staff member
    args              jsonb,
    result            jsonb,
    latency_ms        integer,
    build_fingerprint text,
    created_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX tool_audit_session ON pellier.tool_audit (session_id, created_at);

CREATE FUNCTION pellier.tool_audit_fill_once() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'pellier.tool_audit is append-only evidence; DELETE is not permitted'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF OLD.result IS NOT NULL OR OLD.latency_ms IS NOT NULL THEN
        RAISE EXCEPTION 'pellier.tool_audit row % already finalized', OLD.audit_id
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (NEW.audit_id, NEW.session_id, NEW.tool, NEW.caller, NEW.args,
        NEW.build_fingerprint, NEW.created_at)
       IS DISTINCT FROM
       (OLD.audit_id, OLD.session_id, OLD.tool, OLD.caller, OLD.args,
        OLD.build_fingerprint, OLD.created_at) THEN
        RAISE EXCEPTION 'pellier.tool_audit identity columns are immutable'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER tool_audit_fill_once
    BEFORE UPDATE OR DELETE ON pellier.tool_audit
    FOR EACH ROW EXECUTE FUNCTION pellier.tool_audit_fill_once();


-- ===========================================================================
-- 10. retrieval_receipts: how one search ranked its results
-- ===========================================================================
-- Each search_products call writes one receipt: the plan, both ranked lists,
-- the fused RRF scores, the rerank scores, and a snapshot of every cited
-- product as it was shown. Lab 1 recomputes the RRF scores from these ranks.
-- Append-only.

CREATE TABLE pellier.retrieval_receipts (
    receipt_id             bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
    turn_id                text,
    session_id             text,
    principal_sub          text,
    rail                   text,             -- in-process or gateway-mcp
    trace_id               text,
    query_hash             text NOT NULL,
    query_preview          text,
    search_plan            jsonb NOT NULL,
    hard_constraints       jsonb NOT NULL DEFAULT '{}',
    soft_preferences       jsonb NOT NULL DEFAULT '{}',
    exclusions             jsonb NOT NULL DEFAULT '[]',
    relaxations            jsonb NOT NULL DEFAULT '[]',
    embedding_model        text,
    rerank_model           text,
    retrieval_config       jsonb NOT NULL DEFAULT '{}',
    index_parameters       jsonb NOT NULL DEFAULT '{}',
    candidate_product_ids  jsonb NOT NULL DEFAULT '[]',
    vector_ranks           jsonb NOT NULL DEFAULT '{}',  -- product id -> rank
    lexical_ranks          jsonb NOT NULL DEFAULT '{}',  -- product id -> rank
    rrf_scores             jsonb NOT NULL DEFAULT '{}',  -- product id -> fused score
    rerank_scores          jsonb NOT NULL DEFAULT '{}',
    merchandising_rules    jsonb NOT NULL DEFAULT '[]',
    memory_record_ids_used jsonb NOT NULL DEFAULT '[]',
    citation_ids           jsonb NOT NULL DEFAULT '[]',
    citation_snapshots     jsonb NOT NULL DEFAULT '[]',
    citation_snapshot_hash text,
    latency_breakdown      jsonb NOT NULL DEFAULT '{}',
    modeled_cost_usd       numeric(12,6),
    created_at             timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX retrieval_receipts_turn ON pellier.retrieval_receipts (turn_id, created_at DESC);
CREATE INDEX retrieval_receipts_session ON pellier.retrieval_receipts (session_id, created_at DESC);

CREATE FUNCTION pellier.retrieval_receipts_append_only() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'retrieval_receipts are append-only';
END $$;

CREATE TRIGGER retrieval_receipts_append_only
    BEFORE UPDATE OR DELETE ON pellier.retrieval_receipts
    FOR EACH ROW EXECUTE FUNCTION pellier.retrieval_receipts_append_only();


-- ===========================================================================
-- 11. Who may read what
-- ===========================================================================
-- The application connects as the database owner. These paths use that
-- connection as it is:
--   * catalog, stock and return-policy reads, which are not about any one
--     customer (search_products, browse_department, compare_products,
--     check_stock, get_return_policy);
--   * the approvals writes: a shopper's credit request (ask_a_person), the
--     Advisor's proposal and Nadia's decision. They record decisions, not
--     money; a role of their own is the next boundary a team would draw;
--   * the evidence writes to tool_audit and retrieval_receipts;
--   * a signed-in shopper's name and preferences, read at the start of a
--     turn (pellier_agent may read only id and cognito_username);
--   * three Operator reads of one client: the client record's orders and
--     tickets (routes/operator.py), the Advisor's received returns
--     (services/operator_graph.py) and the orders a review covers
--     (services/operator_review.py). Staff may read any client, and these
--     are fixed SQL for the client the desk opened, not a model's tool call,
--     so there is no signed-in shopper to name. require_operator gates them.
--
-- Reads of one customer's orders and tickets on that customer's behalf run as
-- pellier_agent instead: get_orders and get_tickets, whether a shopper's agent
-- or the Operator's Investigator asks, and the order history and order count
-- a signed-in shopper's turn starts with. Each runs inside a transaction that
-- sets the role and names one customer:
--
--     SET LOCAL ROLE pellier_agent;
--     SELECT set_config('pellier.principal_username', 'theo', true);
--
-- pellier/backend/services/database.py and scripts/deploy/common/dataapi.py
-- are the two places that do this. Who is named depends on the rail. In
-- process, the customer comes from the signed token (for the Investigator,
-- the client the desk opened). On the Gateway, it is the customer Cedar's
-- owner-only permit admitted. Either way the policies below return only that
-- customer's rows, even if the tool's own SQL asks for someone else's. With
-- no name set, the role sees nothing.
--
-- The staff credit path runs as pellier_credit_writer, the same way, on both
-- rails:
--
--     SET LOCAL ROLE pellier_credit_writer;
--     SELECT pellier.give_store_credit(...);
--
-- The role may call give_store_credit and nothing else. The function runs
-- with its owner's rights and a pinned search_path, so the only credit the
-- role can write is one the function's checks admit, and it cannot insert,
-- change or delete a credit row, an order's credit or an approval itself. The
-- trigger on store_credits covers inserts only; this is what stops a later
-- UPDATE of an approved amount, which the owner could otherwise issue.
--
-- Both roles contain a wrong query, not an untrusted session. A session
-- that can run any SQL can set the name itself or reset the role: each role
-- is only as good as the code that binds it. The application on the
-- instance connects as the owner and sets the role per transaction. The
-- Gateway's store-tools Lambda has its own login, pellier_store_tools, which
-- holds no privilege on customer data and can only become one of these two
-- roles, so a fault in that Lambda cannot act as the owner. Which customer it
-- binds is still its code's choice, checked first by Cedar at the Gateway.

-- Roles are shared by every database on the cluster, so each is created once.
-- NOBYPASSRLS keeps the policies binding; the owner joins the pellier roles to
-- SET ROLE into them. Nobody joins rds_pgaudit (see below).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pellier_agent') THEN
        CREATE ROLE pellier_agent NOLOGIN NOINHERIT NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pellier_credit_writer') THEN
        CREATE ROLE pellier_credit_writer NOLOGIN NOINHERIT NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'rds_pgaudit') THEN
        CREATE ROLE rds_pgaudit NOLOGIN NOBYPASSRLS;
    END IF;
    -- The store tools' own login, used by the Gateway's Lambda through the RDS Data API.
    -- Created without LOGIN; bootstrap sets LOGIN and the password from its secret.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pellier_store_tools') THEN
        CREATE ROLE pellier_store_tools NOLOGIN NOINHERIT NOBYPASSRLS;
    END IF;
    -- The credit function's owner, whose rights the function runs with. Nobody logs in as
    -- it. BYPASSRLS gives it the table owner's view of orders; the function checks each
    -- order's customer itself.
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pellier_credit_owner') THEN
        CREATE ROLE pellier_credit_owner NOLOGIN NOINHERIT BYPASSRLS;
    END IF;
END $$;
GRANT pellier_agent TO CURRENT_USER;
GRANT pellier_credit_writer TO CURRENT_USER;
-- So the owner can read the login's statements (Lab 3's workload check sets each role).
GRANT pellier_store_tools TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
-- So the owner can still alter the credit function and grant EXECUTE on it (Lab 4B).
GRANT pellier_credit_owner TO CURRENT_USER;

-- Database evidence for the credit path. pgAudit's object auditing logs every statement
-- that touches a table its audit role (pgaudit.role, rds_pgaudit on Aurora) holds a
-- privilege on, whoever runs it: the credit function under its owner's rights included,
-- because every login that writes a credit is a member of pellier_credit_owner (below).
-- rds_pgaudit cannot log in and is never a session's role; these two privileges only mark
-- what is audited. tool_audit records what the application ran; this records what reached
-- the table, one log line per INSERT or UPDATE, in the cluster's exported PostgreSQL log.
GRANT INSERT, UPDATE ON pellier.store_credits TO rds_pgaudit;

-- What the role may touch: the two customer tables, the catalog get_orders
-- joins, and the two customer columns the policies read. INSERT on tickets is
-- there for Lab 3's proof that a write for another customer is refused; the
-- application never writes tickets as this role.
GRANT USAGE ON SCHEMA pellier TO pellier_agent;
GRANT SELECT ON pellier.product_catalog TO pellier_agent;
GRANT SELECT (id, cognito_username) ON pellier.customers TO pellier_agent;
GRANT SELECT ON pellier.orders TO pellier_agent;
GRANT SELECT, INSERT ON pellier.support_tickets TO pellier_agent;

-- What the store tools' login may do on its own: read the catalog, the stock and the
-- return policy, open a credit request, and write the audit ledger and a search's
-- retrieval receipt (every column but the id and time the table sets). It holds nothing on
-- customers, orders, tickets or credits. For those it must become pellier_agent or
-- pellier_credit_writer for one transaction (SET LOCAL ROLE), and NOINHERIT plus
-- INHERIT FALSE mean it gains nothing from either role until it does.
GRANT pellier_agent TO pellier_store_tools WITH INHERIT FALSE, SET TRUE;
GRANT pellier_credit_writer TO pellier_store_tools WITH INHERIT FALSE, SET TRUE;
GRANT USAGE ON SCHEMA pellier TO pellier_store_tools;
GRANT SELECT ON pellier.product_catalog, pellier.warehouse_inventory, pellier.return_policies
    TO pellier_store_tools;
GRANT INSERT (session_id, tool, caller, args, result, latency_ms, build_fingerprint)
    ON pellier.tool_audit TO pellier_store_tools;
GRANT INSERT (customer_id, tool, status, source_turn_id, issue, requested_by_sub, requester_kind),
      SELECT (id, customer_id, tool, status)
    ON pellier.approvals TO pellier_store_tools;
GRANT INSERT (turn_id, session_id, principal_sub, rail, trace_id, query_hash, query_preview,
              search_plan, hard_constraints, soft_preferences, exclusions, relaxations,
              embedding_model, rerank_model, retrieval_config, index_parameters,
              candidate_product_ids, vector_ranks, lexical_ranks, rrf_scores, rerank_scores,
              merchandising_rules, memory_record_ids_used, citation_ids, citation_snapshots,
              citation_snapshot_hash, latency_breakdown, modeled_cost_usd),
      SELECT (receipt_id)
    ON pellier.retrieval_receipts TO pellier_store_tools;

-- The credit function's owner holds what the function reads and writes, not the database
-- owner's rights: the approved review it pays (a FOR UPDATE row lock needs an UPDATE
-- privilege; the function changes no review), the credit row and the orders it covers.
GRANT USAGE ON SCHEMA pellier TO pellier_credit_owner;
GRANT SELECT ON pellier.approvals, pellier.orders, pellier.store_credits TO pellier_credit_owner;
GRANT SELECT (id, name) ON pellier.customers TO pellier_credit_owner;
GRANT INSERT (approval_id, customer_id, amount_cents, reason, issued_by, idempotency_key)
    ON pellier.store_credits TO pellier_credit_owner;
GRANT UPDATE (store_credit_id) ON pellier.orders TO pellier_credit_owner;
GRANT UPDATE (status) ON pellier.approvals TO pellier_credit_owner;
-- A new owner needs CREATE on the schema. Aurora's master user is let through without it;
-- PostgreSQL's other non-superusers are not. The grant lasts for this one statement.
GRANT CREATE ON SCHEMA pellier TO pellier_credit_owner;
ALTER FUNCTION pellier.give_store_credit(text, text, integer, text, text)
    OWNER TO pellier_credit_owner;
REVOKE CREATE ON SCHEMA pellier FROM pellier_credit_owner;
-- pgAudit logs a statement only when the session's login is a member of the role it runs
-- as (pgaudit.c, log_select_dml), so a credit the Lambda writes, which runs as this owner,
-- would leave no audit line unless the login belongs to it. INHERIT FALSE and SET FALSE:
-- the login passes that test and gains nothing from the role.
GRANT pellier_credit_owner TO pellier_store_tools WITH INHERIT FALSE, SET FALSE;

-- What the credit-writer role may touch: the credit function, run with its owner's
-- rights, and no table. EXECUTE is the whole key, so it is revoked from PUBLIC
-- beside the grant. workshop/lab-4-credit-writer.sql is Lab 4's build of these
-- three statements, and it proves each of them on every run.
-- === SHIPPED STATE - Lab 4 credit writer: START ===
GRANT USAGE ON SCHEMA pellier TO pellier_credit_writer;
ALTER FUNCTION pellier.give_store_credit(text, text, integer, text, text)
    SECURITY DEFINER SET search_path = pg_catalog, pg_temp;
REVOKE ALL ON FUNCTION pellier.give_store_credit(text, text, integer, text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION pellier.give_store_credit(text, text, integer, text, text)
    TO pellier_credit_writer;
-- === SHIPPED STATE - Lab 4 credit writer: END ===

ALTER TABLE pellier.orders ENABLE ROW LEVEL SECURITY;
ALTER TABLE pellier.support_tickets ENABLE ROW LEVEL SECURITY;

-- A row belongs to the customer whose sign-in name the session carries.
-- The same expression decides which rows the role sees (USING) and which rows
-- it may write (WITH CHECK).
-- === SHIPPED STATE - Lab 3 row ownership: START ===
CREATE POLICY orders_own_rows ON pellier.orders TO pellier_agent
    USING (customer_id = (SELECT id FROM pellier.customers
                           WHERE cognito_username = current_setting('pellier.principal_username', true)))
    WITH CHECK (customer_id = (SELECT id FROM pellier.customers
                                WHERE cognito_username = current_setting('pellier.principal_username', true)));

CREATE POLICY support_tickets_own_rows ON pellier.support_tickets TO pellier_agent
    USING (customer_id = (SELECT id FROM pellier.customers
                           WHERE cognito_username = current_setting('pellier.principal_username', true)))
    WITH CHECK (customer_id = (SELECT id FROM pellier.customers
                                WHERE cognito_username = current_setting('pellier.principal_username', true)));
-- === SHIPPED STATE - Lab 3 row ownership: END ===

-- The staff graph has its own login. Proposal and approval are different
-- privileges: no decision columns, changed terms, credit tables or credit
-- function are writable by this role. One DO statement also lets the existing
-- release provisioner add this role to an event without rebuilding its data.
-- === OPERATOR DATABASE ROLE: START ===
DO $operator_role$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'pellier_operator_tools') THEN
        CREATE ROLE pellier_operator_tools NOLOGIN NOINHERIT NOBYPASSRLS;
    END IF;
    -- Aurora's master user is not a superuser, so it may not name SUPERUSER here, even to
    -- turn it off. It cannot make a superuser either; check instead.
    IF (SELECT rolsuper FROM pg_roles WHERE rolname = 'pellier_operator_tools') THEN
        RAISE EXCEPTION 'pellier_operator_tools is a superuser; drop the role and run setup again';
    END IF;
    ALTER ROLE pellier_operator_tools NOBYPASSRLS NOCREATEROLE NOCREATEDB NOINHERIT;
    GRANT USAGE ON SCHEMA pellier TO pellier_operator_tools;
    GRANT SELECT (id, name, cognito_username) ON pellier.customers TO pellier_operator_tools;
    GRANT SELECT ON pellier.product_catalog, pellier.orders, pellier.support_tickets,
        pellier.return_policies, pellier.store_credits, pellier.approvals TO pellier_operator_tools;
    GRANT INSERT (customer_id, tool, status, args, action_hash, order_ids, issue,
        recommendation, source_turn_id, requested_by_sub, requester_kind)
        ON pellier.approvals TO pellier_operator_tools;
    GRANT UPDATE (status, answered_turn_id, answered_by_review_id)
        ON pellier.approvals TO pellier_operator_tools;
    -- The audit receipt's own columns only, as the store tools' login holds them. REVOKE first,
    -- so re-applying this block to an event also removes the earlier table-wide grant.
    REVOKE INSERT ON pellier.tool_audit FROM pellier_operator_tools;
    GRANT INSERT (session_id, tool, caller, args, result, latency_ms, build_fingerprint)
        ON pellier.tool_audit TO pellier_operator_tools;
    GRANT USAGE ON SEQUENCE pellier.approvals_id_seq, pellier.tool_audit_audit_id_seq
        TO pellier_operator_tools;
    DROP POLICY IF EXISTS operator_orders_case ON pellier.orders;
    CREATE POLICY operator_orders_case ON pellier.orders FOR SELECT TO pellier_operator_tools
        USING (customer_id = (SELECT id FROM pellier.customers
            WHERE cognito_username = current_setting('pellier.principal_username', true)));
    DROP POLICY IF EXISTS operator_tickets_case ON pellier.support_tickets;
    CREATE POLICY operator_tickets_case ON pellier.support_tickets FOR SELECT TO pellier_operator_tools
        USING (customer_id = (SELECT id FROM pellier.customers
            WHERE cognito_username = current_setting('pellier.principal_username', true)));
    -- UPDATE (status) lets this login answer open requests, and column grants cannot
    -- say which rows. A rejected review would otherwise become approved under the
    -- person who rejected it. A decision, once recorded, is final for every login.
    CREATE OR REPLACE FUNCTION pellier.approvals_decision_is_final() RETURNS trigger
    LANGUAGE plpgsql AS $decision$
    BEGIN
        IF OLD.status IN ('approved', 'rejected', 'answered')
           AND (NEW.status, NEW.decided_by, NEW.decided_by_name, NEW.decided_at,
                NEW.answered_turn_id, NEW.answered_by_review_id)
               IS DISTINCT FROM (OLD.status, OLD.decided_by, OLD.decided_by_name,
                                 OLD.decided_at, OLD.answered_turn_id, OLD.answered_by_review_id)
        THEN
            RAISE EXCEPTION 'approval % is already decided (%); a decision cannot change',
                            OLD.id, OLD.status
                USING ERRCODE = 'check_violation', CONSTRAINT = 'approvals_decision_is_final';
        END IF;
        RETURN NEW;
    END $decision$;
    DROP TRIGGER IF EXISTS approvals_decision_is_final ON pellier.approvals;
    CREATE TRIGGER approvals_decision_is_final BEFORE UPDATE ON pellier.approvals
        FOR EACH ROW EXECUTE FUNCTION pellier.approvals_decision_is_final();
END
$operator_role$;
-- === OPERATOR DATABASE ROLE: END ===
