"""PostgreSQL schema definitions, composite FK isolation, RLS enforcement, and idempotent migrations."""

from psycopg_pool import AsyncConnectionPool

SCHEMA_STATEMENTS: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS retailers (
        id SERIAL PRIMARY KEY,
        shop_name TEXT NOT NULL,
        contact_name TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL UNIQUE,
        preferred_lang TEXT NOT NULL DEFAULT 'hi-IN',
        drug_license_no TEXT NOT NULL DEFAULT '',
        drug_license_status TEXT NOT NULL DEFAULT 'VERIFIED'
            CHECK (drug_license_status IN ('VERIFIED', 'PENDING', 'EXPIRED')),
        typical_items_note TEXT NOT NULL DEFAULT '',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    "ALTER TABLE retailers ADD COLUMN IF NOT EXISTS contact_name TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE retailers ADD COLUMN IF NOT EXISTS drug_license_no TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE retailers ADD COLUMN IF NOT EXISTS drug_license_status TEXT NOT NULL DEFAULT 'VERIFIED'",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'retailers_drug_license_status_check') THEN
            ALTER TABLE retailers ADD CONSTRAINT retailers_drug_license_status_check
            CHECK (drug_license_status IN ('VERIFIED', 'PENDING', 'EXPIRED'));
        END IF;
    END $$
    """,
    """
    CREATE TABLE IF NOT EXISTS products (
        id SERIAL PRIMARY KEY,
        name TEXT NOT NULL,
        brand TEXT NOT NULL,
        variant TEXT NOT NULL,
        unit TEXT NOT NULL,
        count_unit TEXT NOT NULL DEFAULT 'pack',
        category TEXT NOT NULL,
        aliases TEXT[] NOT NULL DEFAULT '{}',
        price_paise BIGINT NOT NULL CHECK (price_paise >= 0),
        mrp_paise BIGINT CHECK (mrp_paise >= 0),
        gst_pct NUMERIC(4,2) NOT NULL DEFAULT 5.00,
        schedule_type TEXT NOT NULL DEFAULT 'OTC'
            CHECK (schedule_type IN ('OTC', 'SCHEDULE_K', 'WELLNESS', 'DEVICE', 'LICENCED_SYRUP', 'SCHEDULE_H', 'SCHEDULE_H1')),
        orderable_by_ai BOOLEAN NOT NULL DEFAULT TRUE,
        allow_substitution BOOLEAN NOT NULL DEFAULT TRUE,
        units_per_box INTEGER NOT NULL DEFAULT 1,
        batch_no TEXT,
        expiry_ym TEXT,
        stock INTEGER NOT NULL CHECK (stock >= 0),
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        UNIQUE (name, variant, unit)
    )
    """,
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS count_unit TEXT NOT NULL DEFAULT 'pack'",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS mrp_paise BIGINT CHECK (mrp_paise >= 0)",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS gst_pct NUMERIC(4,2) NOT NULL DEFAULT 5.00",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS schedule_type TEXT NOT NULL DEFAULT 'OTC'",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS orderable_by_ai BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS allow_substitution BOOLEAN NOT NULL DEFAULT TRUE",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS units_per_box INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS batch_no TEXT",
    "ALTER TABLE products ADD COLUMN IF NOT EXISTS expiry_ym TEXT",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'products_schedule_type_check') THEN
            ALTER TABLE products ADD CONSTRAINT products_schedule_type_check
            CHECK (schedule_type IN ('OTC', 'SCHEDULE_K', 'WELLNESS', 'DEVICE', 'LICENCED_SYRUP', 'SCHEDULE_H', 'SCHEDULE_H1'));
        END IF;
    END $$
    """,
    """
    CREATE TABLE IF NOT EXISTS call_sessions (
        id UUID PRIMARY KEY,
        retailer_id INTEGER REFERENCES retailers(id) ON DELETE SET NULL,
        caller_phone TEXT,
        direction TEXT NOT NULL DEFAULT 'web',
        exotel_call_sid TEXT,
        exotel_stream_sid TEXT,
        language TEXT NOT NULL DEFAULT 'unknown',
        status TEXT NOT NULL DEFAULT 'active',
        handoff_reason TEXT,
        handoff_summary_json JSONB,
        active_llm_provider TEXT,
        stt_failure_count INTEGER NOT NULL DEFAULT 0,
        sim_flags_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        transcript_json JSONB NOT NULL DEFAULT '[]'::jsonb,
        started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        ended_at TIMESTAMPTZ
    )
    """,
    "ALTER TABLE call_sessions ADD COLUMN IF NOT EXISTS direction TEXT NOT NULL DEFAULT 'web'",
    "ALTER TABLE call_sessions ADD COLUMN IF NOT EXISTS exotel_call_sid TEXT",
    "ALTER TABLE call_sessions ADD COLUMN IF NOT EXISTS exotel_stream_sid TEXT",
    "ALTER TABLE call_sessions ADD COLUMN IF NOT EXISTS transcript_json JSONB NOT NULL DEFAULT '[]'::jsonb",
    "CREATE INDEX IF NOT EXISTS idx_call_sessions_exotel_sid ON call_sessions(exotel_call_sid)",
    """
    CREATE TABLE IF NOT EXISTS orders (
        id SERIAL PRIMARY KEY,
        call_id UUID NOT NULL REFERENCES call_sessions(id) ON DELETE CASCADE,
        retailer_id INTEGER REFERENCES retailers(id) ON DELETE SET NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        delivery_note TEXT NOT NULL DEFAULT '',
        subtotal_paise BIGINT NOT NULL DEFAULT 0 CHECK (subtotal_paise >= 0),
        total_paise BIGINT NOT NULL DEFAULT 0 CHECK (total_paise >= 0),
        draft_version INTEGER NOT NULL DEFAULT 1,
        readback_version INTEGER,
        idempotency_key TEXT UNIQUE,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        confirmed_at TIMESTAMPTZ,
        UNIQUE (id, call_id)
    )
    """,
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS draft_version INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE orders ADD COLUMN IF NOT EXISTS readback_version INTEGER",
    "ALTER TABLE orders DROP CONSTRAINT IF EXISTS orders_status_check",
    """
    ALTER TABLE orders ADD CONSTRAINT orders_status_check
        CHECK (status IN ('draft', 'awaiting_confirmation', 'confirmed', 'human_review', 'cancelled', 'abandoned'))
    """,
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'orders_id_call_id_unique') THEN
            ALTER TABLE orders ADD CONSTRAINT orders_id_call_id_unique UNIQUE (id, call_id);
        END IF;
    END $$
    """,
    # Clean any historical duplicate open drafts on the same call_id before applying partial unique index
    """
    WITH ranked AS (
        SELECT id, ROW_NUMBER() OVER (PARTITION BY call_id ORDER BY id DESC) AS rn
        FROM orders
        WHERE status IN ('draft', 'awaiting_confirmation')
    )
    UPDATE orders SET status = 'abandoned'
    WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uniq_open_order_per_call
    ON orders (call_id)
    WHERE status IN ('draft', 'awaiting_confirmation')
    """,
    """
    CREATE TABLE IF NOT EXISTS order_items (
        id SERIAL PRIMARY KEY,
        order_id INTEGER NOT NULL,
        call_id UUID NOT NULL,
        product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
        product_label TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        unit_price_paise BIGINT NOT NULL CHECK (unit_price_paise >= 0),
        UNIQUE (order_id, product_id),
        FOREIGN KEY (order_id, call_id) REFERENCES orders(id, call_id) ON DELETE CASCADE
    )
    """,
    "ALTER TABLE order_items ADD COLUMN IF NOT EXISTS call_id UUID",
    "UPDATE order_items oi SET call_id = o.call_id FROM orders o WHERE oi.order_id = o.id AND oi.call_id IS NULL",
    "ALTER TABLE order_items ALTER COLUMN call_id SET NOT NULL",
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'order_items_order_id_call_id_fkey') THEN
            ALTER TABLE order_items ADD CONSTRAINT order_items_order_id_call_id_fkey
                FOREIGN KEY (order_id, call_id) REFERENCES orders(id, call_id) ON DELETE CASCADE;
        END IF;
    END $$
    """,
    """
    CREATE TABLE IF NOT EXISTS callback_requests (
        id SERIAL PRIMARY KEY,
        call_id UUID NOT NULL REFERENCES call_sessions(id) ON DELETE CASCADE,
        retailer_id INTEGER REFERENCES retailers(id) ON DELETE SET NULL,
        order_id INTEGER REFERENCES orders(id) ON DELETE SET NULL,
        preferred_time TEXT NOT NULL DEFAULT '',
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS call_events (
        id SERIAL PRIMARY KEY,
        call_id UUID REFERENCES call_sessions(id) ON DELETE CASCADE,
        trace_id TEXT,
        event_type TEXT NOT NULL,
        severity TEXT NOT NULL DEFAULT 'info',
        payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS agent_settings (
        id INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
        default_language TEXT NOT NULL DEFAULT 'auto',
        language_mode TEXT NOT NULL DEFAULT 'auto_mirror'
            CHECK (language_mode IN ('auto_mirror', 'fixed')),
        enabled_languages JSONB NOT NULL DEFAULT '["te-IN", "hi-IN", "en-IN"]'::jsonb,
        tts_speaker TEXT NOT NULL DEFAULT 'shubh_enhi_ads',
        tts_provider TEXT NOT NULL DEFAULT 'cartesia',
        language_voices JSONB NOT NULL DEFAULT '{"te-IN": "kavitha_te_conversation", "hi-IN": "aparna_hi_customer", "en-IN": "roopa_en_conversational"}'::jsonb,
        cartesia_voices JSONB NOT NULL DEFAULT '{}'::jsonb,
        custom_greetings JSONB NOT NULL DEFAULT '{}'::jsonb,
        tts_pace REAL NOT NULL DEFAULT 1.0 CHECK (tts_pace >= 0.5 AND tts_pace <= 2.0),
        after_hours_mode BOOLEAN NOT NULL DEFAULT FALSE,
        voice_notes TEXT NOT NULL DEFAULT '',
        custom_greeting TEXT NOT NULL DEFAULT '',
        updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
    )
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS after_hours_mode BOOLEAN NOT NULL DEFAULT FALSE
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS enabled_languages JSONB NOT NULL DEFAULT '["te-IN", "hi-IN", "en-IN"]'::jsonb
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS language_voices JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS custom_greetings JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS tts_provider TEXT NOT NULL DEFAULT 'cartesia'
    """,
    """
    ALTER TABLE agent_settings
        ADD COLUMN IF NOT EXISTS cartesia_voices JSONB NOT NULL DEFAULT '{}'::jsonb
    """,
    """
    UPDATE agent_settings
    SET tts_provider = 'cartesia', updated_at = NOW()
    WHERE id = 1 AND tts_provider IN ('auto', 'sarvam')
    """,
    """
    INSERT INTO agent_settings (id, default_language, language_mode, enabled_languages, tts_speaker, language_voices, custom_greetings, tts_pace, voice_notes, custom_greeting)
    VALUES (
        1,
        'auto',
        'auto_mirror',
        '["te-IN", "hi-IN", "en-IN"]'::jsonb,
        'shubh_enhi_ads',
        '{"te-IN": "kavitha_te_conversation", "hi-IN": "aparna_hi_customer", "en-IN": "roopa_en_conversational"}'::jsonb,
        '{}'::jsonb,
        1.0,
        '',
        ''
    )
    ON CONFLICT (id) DO NOTHING
    """,
    # Migrate pre-3-language-lock agent_settings rows cleanly to ["te-IN", "hi-IN", "en-IN"] + per-lang voices
    """
    UPDATE agent_settings
    SET enabled_languages = '["te-IN", "hi-IN", "en-IN"]'::jsonb,
        default_language = CASE WHEN default_language IN ('auto', 'te-IN', 'hi-IN', 'en-IN') THEN default_language ELSE 'auto' END,
        language_voices = '{"te-IN": "kavitha_te_conversation", "hi-IN": "aparna_hi_customer", "en-IN": "roopa_en_conversational"}'::jsonb,
        tts_speaker = CASE WHEN tts_speaker LIKE '%_te_%' OR tts_speaker LIKE '%_hi_%' OR tts_speaker LIKE '%_enhi_%' OR tts_speaker LIKE '%_en_%' THEN tts_speaker ELSE 'shubh_enhi_ads' END,
        updated_at = NOW()
    WHERE id = 1 AND (language_voices = '{}'::jsonb OR NOT (enabled_languages @> '["te-IN", "hi-IN", "en-IN"]'::jsonb AND enabled_languages <@ '["te-IN", "hi-IN", "en-IN"]'::jsonb AND (language_voices ? 'te-IN')))
    """,
    """
    UPDATE agent_settings
    SET language_mode = 'auto_mirror', updated_at = NOW()
    WHERE id = 1 AND default_language = 'auto' AND language_mode = 'fixed'
    """,
    "CREATE INDEX IF NOT EXISTS idx_products_category ON products(category)",
    "CREATE INDEX IF NOT EXISTS idx_call_sessions_status ON call_sessions(status)",
    "CREATE INDEX IF NOT EXISTS idx_orders_call_id ON orders(call_id)",
    "CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)",
    "CREATE INDEX IF NOT EXISTS idx_order_items_call_id ON order_items(call_id)",
    "CREATE INDEX IF NOT EXISTS idx_call_events_call_id ON call_events(call_id)",
    "CREATE INDEX IF NOT EXISTS idx_call_events_created_at ON call_events(created_at DESC)",
    # Non-privileged RLS enforcement role (PostgreSQL superuser bypasses RLS; call transactions use SET LOCAL ROLE voiceorder_rls)
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'voiceorder_rls') THEN
            CREATE ROLE voiceorder_rls NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
        END IF;
    END $$
    """,
    "GRANT USAGE ON SCHEMA public TO voiceorder_rls",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO voiceorder_rls",
    "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO voiceorder_rls",
    "ALTER TABLE orders ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE orders FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS orders_call_isolation ON orders",
    """
    CREATE POLICY orders_call_isolation ON orders FOR ALL
    USING (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    """,
    "ALTER TABLE order_items ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE order_items FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS order_items_call_isolation ON order_items",
    """
    CREATE POLICY order_items_call_isolation ON order_items FOR ALL
    USING (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    """,
    "ALTER TABLE call_events ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE call_events FORCE ROW LEVEL SECURITY",
    "DROP POLICY IF EXISTS call_events_call_isolation ON call_events",
    """
    CREATE POLICY call_events_call_isolation ON call_events FOR ALL
    USING (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    WITH CHECK (
        current_setting('app.scope', true) = 'dashboard'
        OR call_id = NULLIF(current_setting('app.current_call_id', true), '')::uuid
    )
    """,
]


async def ensure_schema(pool: AsyncConnectionPool) -> None:
    """Create domain tables, composite isolation FKs, indexes, and Postgres RLS policies idempotently."""
    async with pool.connection() as conn:
        for stmt in SCHEMA_STATEMENTS:
            await conn.execute(stmt)
