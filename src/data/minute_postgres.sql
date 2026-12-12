BEGIN;
SELECT pg_advisory_xact_lock(hashtext('dsa_schema_migrations'));

CREATE TABLE IF NOT EXISTS dsa_schema_migrations (
    version integer PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

DO $migration$
BEGIN
    IF EXISTS (SELECT FROM dsa_schema_migrations WHERE version > 10) THEN
        RAISE EXCEPTION 'DSA 数据库结构比当前应用更新';
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 1) THEN
        CREATE TABLE minute_bar_facts (
            series jsonb NOT NULL,
            closed_at timestamptz NOT NULL,
            content_hash text NOT NULL,
            trading_date date NOT NULL,
            source_label text NOT NULL,
            timestamp_convention text NOT NULL CHECK (timestamp_convention IN ('interval-start', 'interval-end')),
            open numeric NOT NULL,
            high numeric NOT NULL,
            low numeric NOT NULL,
            close numeric NOT NULL,
            volume numeric CHECK (volume >= 0),
            amount numeric CHECK (amount >= 0),
            completion_status text NOT NULL CHECK (completion_status = 'complete'),
            CHECK (low > 0 AND low <= LEAST(open, close) AND high >= GREATEST(open, close)),
            PRIMARY KEY (series, closed_at, content_hash)
        );

        CREATE TABLE minute_bar_observations (
            series jsonb NOT NULL,
            closed_at timestamptz NOT NULL,
            available_at timestamptz NOT NULL CHECK (available_at >= closed_at),
            content_hash text NOT NULL,
            input_fingerprint text NOT NULL,
            source_price_basis jsonb NOT NULL,
            provenance jsonb NOT NULL,
            PRIMARY KEY (series, closed_at, available_at),
            FOREIGN KEY (series, closed_at, content_hash)
                REFERENCES minute_bar_facts (series, closed_at, content_hash)
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (1);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 2) THEN
        CREATE INDEX minute_bar_observations_route_close_idx
            ON minute_bar_observations ((series - 'exchange'), closed_at, available_at);
        INSERT INTO dsa_schema_migrations (version) VALUES (2);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 3) THEN
        CREATE TABLE minute_history_reservations (
            account_key text NOT NULL, symbol text NOT NULL, reserved_at timestamptz NOT NULL,
            PRIMARY KEY (account_key, symbol)
        );
        CREATE TABLE minute_history_backoff (
            provider text PRIMARY KEY, retry_at timestamptz NOT NULL
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (3);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 4) THEN
        CREATE TABLE thesis_ledger_account_access (provider_id TEXT PRIMARY KEY, identity BYTEA NOT NULL, report_json TEXT NOT NULL);
        CREATE TABLE thesis_ledger_capability_verification (route_id TEXT PRIMARY KEY, context_id BYTEA NOT NULL, evidence_json TEXT NOT NULL);
        CREATE TABLE thesis_ledger_provider_config (
            provider_id TEXT PRIMARY KEY,
            enabled INTEGER NOT NULL DEFAULT 1,
            settings_json TEXT NOT NULL DEFAULT '{}',
            credential_ciphertext TEXT,
            secret_key_version TEXT,
            config_version BIGINT NOT NULL DEFAULT 0,
            credential_version BIGINT NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE thesis_ledger_provider_oauth_session (
            session_id TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            client_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('starting','authorizing','succeeded','failed','cancelled','expired')),
            credential_version BIGINT NOT NULL,
            authorization_url TEXT,
            created_at BIGINT NOT NULL,
            expires_at BIGINT NOT NULL,
            error_code TEXT
        );
        CREATE TABLE thesis_ledger_provider_tombstone (
            provider_id TEXT PRIMARY KEY,
            display_name TEXT NOT NULL,
            reason TEXT,
            metadata_json TEXT NOT NULL DEFAULT '{}',
            removed_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX thesis_ledger_oauth_pending_provider
            ON thesis_ledger_provider_oauth_session(provider_id)
            WHERE status IN ('starting', 'authorizing');
        INSERT INTO dsa_schema_migrations (version) VALUES (4);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 5) THEN
        CREATE TABLE thesis_ledger_policy_state (
            consumer TEXT PRIMARY KEY,
            revision BIGINT NOT NULL,
            enabled BIGINT NOT NULL,
            routes_json TEXT NOT NULL,
            status TEXT NOT NULL,
            effective_json TEXT NOT NULL,
            last_error_json TEXT,
            request_id TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE thesis_ledger_policy_history (
            consumer TEXT NOT NULL,
            revision BIGINT NOT NULL,
            enabled BIGINT NOT NULL,
            routes_json TEXT NOT NULL,
            status TEXT NOT NULL,
            effective_json TEXT NOT NULL,
            last_error_json TEXT,
            request_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (consumer, revision)
        );
        CREATE TABLE "thesis_ledger_route_admission_v3" (
            consumer TEXT NOT NULL,
            route_key_json TEXT NOT NULL,
            provider_id TEXT NOT NULL,
            upstream_source TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('admitted', 'invalid', 'revoked')),
            evidence_ref TEXT NOT NULL,
            evidence_sha256 TEXT NOT NULL,
            scope_symbols_json TEXT NOT NULL,
            scope_date_from TEXT NOT NULL,
            scope_date_to TEXT NOT NULL,
            adapter_revision TEXT NOT NULL,
            source_revision TEXT NOT NULL,
            credential_revision TEXT NOT NULL,
            valid_from TEXT NOT NULL,
            valid_until TEXT,
            recorded_by TEXT NOT NULL,
            record_version BIGINT NOT NULL DEFAULT 1,
            recorded_at TEXT NOT NULL,
            invalidated_at TEXT,
            invalidation_reason TEXT,
            PRIMARY KEY (consumer, route_key_json, provider_id, upstream_source)
        );
        CREATE TABLE thesis_ledger_provider_health (
            scope_key TEXT PRIMARY KEY,
            provider_id TEXT NOT NULL,
            capability TEXT NOT NULL,
            instrument_type TEXT NOT NULL,
            state TEXT NOT NULL,
            circuit TEXT NOT NULL DEFAULT 'closed',
            consecutive_failures BIGINT NOT NULL DEFAULT 0,
            latency_ms BIGINT,
            error_code TEXT,
            checked_at TEXT NOT NULL
        );
        CREATE INDEX thesis_ledger_route_admission_v3_validity_idx
            ON thesis_ledger_route_admission_v3 (consumer, status, valid_until);
        INSERT INTO dsa_schema_migrations (version) VALUES (5);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 6) THEN
        CREATE TABLE thesis_ledger_catalog_generation (
            generation BIGINT PRIMARY KEY,
            checksum TEXT NOT NULL,
            cursor TEXT NOT NULL,
            complete BIGINT NOT NULL,
            items_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE thesis_ledger_catalog_job (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            scope TEXT NOT NULL DEFAULT 'CN',
            generation BIGINT NOT NULL,
            checksum TEXT NOT NULL,
            error_json TEXT,
            owner TEXT,
            lease_expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE thesis_ledger_catalog_ack (
            consumer TEXT PRIMARY KEY,
            generation BIGINT NOT NULL,
            checksum TEXT NOT NULL,
            cursor TEXT NOT NULL,
            acknowledged_at TEXT NOT NULL
        );
        CREATE INDEX thesis_ledger_catalog_job_status_lease_idx
            ON thesis_ledger_catalog_job (status, lease_expires_at, created_at);
        INSERT INTO dsa_schema_migrations (version) VALUES (6);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 7) THEN
        CREATE TABLE portfolio_fx_rates (
            id bigint GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY,
            from_currency text NOT NULL,
            to_currency text NOT NULL,
            rate_date date NOT NULL,
            rate double precision NOT NULL,
            source text NOT NULL,
            is_stale boolean NOT NULL,
            -- SQLite 的原时间可带偏移、无时区或为空；保持回读语义。
            updated_at text,
            UNIQUE (from_currency, to_currency, rate_date)
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (7);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 8) THEN
        CREATE SCHEMA rule_monitor;
        CREATE TABLE rule_monitor.config (
            id integer PRIMARY KEY CHECK (id = 1), revision bigint NOT NULL,
            enabled integer NOT NULL, sources text NOT NULL
        );
        CREATE TABLE rule_monitor.schedule (
            id integer PRIMARY KEY CHECK (id = 1), cron text NOT NULL,
            timezone text NOT NULL, next_due double precision NOT NULL
        );
        CREATE TABLE rule_monitor.runs (
            id text PRIMARY KEY, status text NOT NULL, attempt integer NOT NULL DEFAULT 0,
            owner text, lease double precision, sources text NOT NULL,
            created double precision NOT NULL, started double precision, finished double precision,
            documents bigint NOT NULL DEFAULT 0, changed bigint NOT NULL DEFAULT 0,
            unavailable bigint NOT NULL DEFAULT 0, error text
        );
        CREATE INDEX runs_history ON rule_monitor.runs (created DESC, id DESC);
        CREATE TABLE rule_monitor.run_metadata (
            job_id text PRIMARY KEY REFERENCES rule_monitor.runs(id),
            trigger text NOT NULL CHECK (trigger IN ('manual','scheduled'))
        );
        CREATE TABLE rule_monitor.run_failures (
            job_id text NOT NULL REFERENCES rule_monitor.runs(id), kind text NOT NULL,
            identity text NOT NULL, name text NOT NULL, error text NOT NULL,
            PRIMARY KEY (job_id, kind, identity)
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (8);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 9) THEN
        CREATE TABLE rule_monitor.versions (
            kind text NOT NULL, identity text NOT NULL, digest text NOT NULL, raw_digest text,
            dataset text, first_seen text NOT NULL, last_seen text NOT NULL,
            PRIMARY KEY (kind, identity, digest)
        );
        CREATE TABLE rule_monitor.latest (
            kind text NOT NULL, identity text NOT NULL, name text NOT NULL, digest text,
            raw_digest text, dataset text, checked text NOT NULL, succeeded text, changed text,
            status text NOT NULL, error text, PRIMARY KEY (kind, identity)
        );
        CREATE TABLE rule_monitor.version_snapshots (
            kind text NOT NULL, identity text NOT NULL, digest text NOT NULL, format text,
            body bytea, reason text, captured text NOT NULL, PRIMARY KEY (kind, identity, digest),
            FOREIGN KEY (kind, identity, digest) REFERENCES rule_monitor.versions (kind, identity, digest)
        );
        CREATE TABLE rule_monitor.rule_material_coverage_v1 (
            identity text NOT NULL, pack_hash text NOT NULL, material text, outcome text NOT NULL,
            checked double precision NOT NULL, next_check double precision NOT NULL, evidence text NOT NULL,
            PRIMARY KEY (identity, pack_hash)
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (9);
    END IF;
    IF NOT EXISTS (SELECT FROM dsa_schema_migrations WHERE version = 10) THEN
        CREATE TABLE tencent_stock_five_minute_observations (
            symbol text NOT NULL,
            closed_at timestamptz NOT NULL,
            observed_at timestamptz NOT NULL,
            latest_label timestamptz,
            ohlc numeric[],
            first_seen_at timestamptz,
            confirmed_at timestamptz,
            PRIMARY KEY (symbol, closed_at, observed_at),
            CHECK (ohlc IS NULL OR (latest_label IS NOT NULL AND cardinality(ohlc) = 4)),
            CHECK (first_seen_at <= observed_at),
            CHECK (confirmed_at IS NULL OR
                (first_seen_at IS NOT NULL AND confirmed_at BETWEEN closed_at AND observed_at))
        );
        INSERT INTO dsa_schema_migrations (version) VALUES (10);
    END IF;
END
$migration$;
COMMIT;
