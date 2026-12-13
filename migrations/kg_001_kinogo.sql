-- KinoGo: everything the master for KinoGo servers adds to kinoapi's database, in one migration.
--
-- Names starting with "kg_" keep it apart from upstream's numbered migrations (the runner applies every missing
-- file in name order). Idempotent: it can run again over a database that already has it.

-- ==========================================================================================================
-- KinoGo: the trackers' releases and their torrents' tracks.
--
-- These tables are ours, not part of the catalog: catalog-sync never exports or imports them, and the public
-- dump leaves them out.

-- a tracker's release, as its catalog walk saw it: (tracker, its own id)
CREATE TABLE IF NOT EXISTS releases (
  tracker    TEXT    NOT NULL,
  ref        TEXT    NOT NULL,
  title      TEXT    NOT NULL,
  search     TEXT    NOT NULL DEFAULT '',
  details    TEXT    NOT NULL DEFAULT '',
  magnet     TEXT    NOT NULL DEFAULT '', -- bare: no passkey, no tracker announce of an account
  infohash   TEXT    NOT NULL DEFAULT '',
  cat        TEXT    NOT NULL DEFAULT '',
  size       BIGINT  NOT NULL DEFAULT 0,
  seeders    INTEGER NOT NULL DEFAULT 0,
  leechers   INTEGER NOT NULL DEFAULT 0,
  grabs      INTEGER NOT NULL DEFAULT 0,
  date       BIGINT  NOT NULL DEFAULT 0,
  extra      TEXT    NOT NULL DEFAULT '',
  first_seen BIGINT  NOT NULL DEFAULT 0,
  updated    BIGINT  NOT NULL DEFAULT 0,
  tsv        TSVECTOR GENERATED ALWAYS AS (to_tsvector('simple', search)) STORED,
  PRIMARY KEY (tracker, ref)
);
CREATE INDEX IF NOT EXISTS releases_tsv ON releases USING gin (tsv);
CREATE INDEX IF NOT EXISTS releases_infohash ON releases (infohash) WHERE infohash <> '';
CREATE INDEX IF NOT EXISTS releases_unprobed ON releases (seeders DESC, infohash) WHERE infohash <> '';
-- the panel's feed of the releases new to the table
CREATE INDEX IF NOT EXISTS releases_new ON releases (tracker, first_seen DESC);

-- a torrent's tracks (TorrServer's probe), by its info hash
CREATE TABLE IF NOT EXISTS probes (
  hash         TEXT PRIMARY KEY CHECK (hash ~ '^[0-9a-f]{40}$'),
  file         TEXT    NOT NULL DEFAULT '',
  clpi         BOOLEAN NOT NULL DEFAULT false,
  duration     REAL    NOT NULL DEFAULT 0,
  video        TEXT    NOT NULL DEFAULT '',
  at           BIGINT  NOT NULL DEFAULT 0,
  videos       INTEGER NOT NULL DEFAULT 0,
  season_from  INTEGER NOT NULL DEFAULT 0,
  season_to    INTEGER NOT NULL DEFAULT 0,
  episode_from INTEGER NOT NULL DEFAULT 0,
  episode_to   INTEGER NOT NULL DEFAULT 0,
  episodes     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS probe_tracks (
  hash     TEXT    NOT NULL REFERENCES probes (hash) ON DELETE CASCADE,
  kind     TEXT    NOT NULL CHECK (kind IN ('audio', 'sub')),
  ord      INTEGER NOT NULL,
  n        INTEGER NOT NULL DEFAULT 0,
  lang     TEXT    NOT NULL DEFAULT '',
  title    TEXT    NOT NULL DEFAULT '',
  voice    TEXT    NOT NULL DEFAULT '',
  codec    TEXT    NOT NULL DEFAULT '',
  channels INTEGER NOT NULL DEFAULT 0,
  kbps     INTEGER NOT NULL DEFAULT 0,
  profile  TEXT    NOT NULL DEFAULT '',
  dflt     BOOLEAN NOT NULL DEFAULT false,
  file     BOOLEAN NOT NULL DEFAULT false,
  forced   BOOLEAN NOT NULL DEFAULT false,
  PRIMARY KEY (hash, kind, ord)
);

-- a release's link to its torrent's tracks: sha1 of its ref ("<source>|<path>") -> the info hash
CREATE TABLE IF NOT EXISTS probe_refs (
  ref  TEXT PRIMARY KEY CHECK (ref ~ '^[0-9a-f]{40}$'),
  hash TEXT NOT NULL REFERENCES probes (hash) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS probe_refs_hash ON probe_refs (hash);

-- the tracks KinoGo servers read and hand in (TorrServer's ffprobe answer and file list, as they came): parsed,
-- kept in probes, then deleted here
CREATE TABLE IF NOT EXISTS probe_inbox (
  id      BIGSERIAL PRIMARY KEY,
  at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  user_id BIGINT,
  body    JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS probe_inbox_user ON probe_inbox (user_id, at);

-- ==========================================================================================================
-- Upstream's own source-side objects that the public catalog dump strips out.
--
-- The dump keeps api_migrations from its source, so migrations 025-126 count as applied after a restore, but the
-- dump removes the functions and triggers they made (docs/data.md: "Остальные триггеры и функции ... из дампа
-- удаляются"). A node restored from the dump that runs the workers itself then lacks them: daily-updater fails on
-- set_database_sync_capture, provider quotas, rating guards, duplicate external id guard and is_fully_scanned are
-- gone.
--
-- Nothing here is new: these are the final definitions those upstream migrations produce (025, 026, 027, 031, 032,
-- 045, 048, 049, 052, 074, 075, 076, 079, 082, 107, 118, 121, 123, 125, 126), taken by running them in order on an
-- empty copy of the restored schema and reading the result back with pg_get_functiondef / pg_get_triggerdef. Tables
-- and columns already match; only these 16 functions, 35 triggers and 3 indexes were missing. Idempotent.

CREATE OR REPLACE FUNCTION public.jsonb_object_length(j jsonb)
 RETURNS integer
 LANGUAGE sql
 IMMUTABLE
RETURN (SELECT (count(*))::integer AS count FROM jsonb_object_keys(jsonb_object_length.j) jsonb_object_keys(jsonb_object_keys))
;

CREATE OR REPLACE FUNCTION public.acquire_provider_token(p_provider text, p_capacity integer, p_refill_per_sec double precision)
 RETURNS double precision
 LANGUAGE plpgsql
AS $function$
DECLARE
  v_tokens DOUBLE PRECISION;
  v_updated TIMESTAMPTZ;
  v_now TIMESTAMPTZ;
BEGIN
  IF p_capacity IS NULL OR p_capacity <= 0 OR p_refill_per_sec IS NULL OR p_refill_per_sec <= 0 THEN
    RETURN 0;
  END IF;

  INSERT INTO provider_token_buckets (provider, tokens, capacity, refill_per_sec, updated_at)
  VALUES (p_provider, p_capacity, p_capacity, p_refill_per_sec, clock_timestamp())
  ON CONFLICT (provider) DO NOTHING;

  SELECT tokens, updated_at INTO v_tokens, v_updated
  FROM provider_token_buckets
  WHERE provider = p_provider
  FOR UPDATE;

  v_now := clock_timestamp();
  v_tokens := LEAST(
    p_capacity::double precision,
    v_tokens + GREATEST(0, EXTRACT(EPOCH FROM (v_now - v_updated))) * p_refill_per_sec
  );

  IF v_tokens >= 1 THEN
    UPDATE provider_token_buckets
    SET tokens = v_tokens - 1,
        capacity = p_capacity,
        refill_per_sec = p_refill_per_sec,
        updated_at = v_now
    WHERE provider = p_provider;
    RETURN 0;
  END IF;

  UPDATE provider_token_buckets
  SET tokens = v_tokens,
      capacity = p_capacity,
      refill_per_sec = p_refill_per_sec,
      updated_at = v_now
  WHERE provider = p_provider;

  RETURN (1 - v_tokens) / p_refill_per_sec;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.block_catalog_sync_truncate()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
BEGIN
  IF current_setting('kino.catalog_sync_truncate_allowed', TRUE) = 'true' THEN
    RETURN NULL;
  END IF;
  RAISE EXCEPTION
    'TRUNCATE is forbidden on catalog sync table % (set kino.catalog_sync_truncate_allowed=true to override)',
    TG_TABLE_NAME;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.capture_catalog_sync_change()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
  source_row JSONB;
  primary_key JSONB;
  old_row JSONB;
  old_primary_key JSONB;
BEGIN
  IF current_setting('kino.catalog_sync_applying', TRUE) = 'true' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
  END IF;

  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN
    source_row := to_jsonb(OLD);
  ELSE
    source_row := to_jsonb(NEW);
  END IF;

  SELECT jsonb_object_agg(entry.key, entry.value)
    INTO primary_key
    FROM jsonb_each(source_row) AS entry
   WHERE entry.key = ANY(TG_ARGV);

  IF primary_key IS NULL OR jsonb_object_length(primary_key) <> array_length(TG_ARGV, 1) THEN
    RAISE EXCEPTION 'Could not capture primary key for %.%', TG_TABLE_SCHEMA, TG_TABLE_NAME;
  END IF;

  IF TG_OP = 'UPDATE' THEN
    old_row := to_jsonb(OLD);
    SELECT jsonb_object_agg(entry.key, entry.value)
      INTO old_primary_key
      FROM jsonb_each(old_row) AS entry
     WHERE entry.key = ANY(TG_ARGV);
    IF old_primary_key IS DISTINCT FROM primary_key THEN
      INSERT INTO catalog_sync_outbox (table_name, operation, key_data, row_data)
      VALUES (TG_TABLE_NAME, 'delete', old_primary_key, NULL)
      ON CONFLICT (table_name, key_data) DO UPDATE SET
        revision = catalog_sync_outbox.revision + 1,
        operation = 'delete',
        row_data = NULL,
        changed_at = NOW();
    END IF;
  END IF;

  INSERT INTO catalog_sync_outbox (table_name, operation, key_data, row_data)
  VALUES (
    TG_TABLE_NAME,
    CASE WHEN TG_OP = 'DELETE' THEN 'delete' ELSE 'upsert' END,
    primary_key,
    CASE WHEN TG_OP = 'DELETE' THEN NULL ELSE source_row END
  )
  ON CONFLICT (table_name, key_data) DO UPDATE SET
    revision = catalog_sync_outbox.revision + 1,
    operation = EXCLUDED.operation,
    row_data = EXCLUDED.row_data,
    changed_at = NOW();

  IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.capture_database_sync_change()
 RETURNS trigger
 LANGUAGE plpgsql
AS $function$
DECLARE
  source_row JSONB;
  primary_key JSONB;
  old_row JSONB;
  old_primary_key JSONB;
BEGIN
  IF current_setting('kino.sync_applying', TRUE) = 'true' THEN
    IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
  END IF;

  IF TG_OP = 'UPDATE' AND OLD IS NOT DISTINCT FROM NEW THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'DELETE' THEN source_row := to_jsonb(OLD); ELSE source_row := to_jsonb(NEW); END IF;
  SELECT jsonb_object_agg(entry.key, entry.value)
    INTO primary_key
    FROM jsonb_each(source_row) AS entry
   WHERE entry.key = ANY(TG_ARGV);

  IF primary_key IS NULL OR jsonb_object_length(primary_key) <> array_length(TG_ARGV, 1) THEN
    RAISE EXCEPTION 'Could not capture primary key for %.%', TG_TABLE_SCHEMA, TG_TABLE_NAME;
  END IF;

  IF TG_OP = 'UPDATE' THEN
    old_row := to_jsonb(OLD);
    SELECT jsonb_object_agg(entry.key, entry.value)
      INTO old_primary_key
      FROM jsonb_each(old_row) AS entry
     WHERE entry.key = ANY(TG_ARGV);
    IF old_primary_key IS DISTINCT FROM primary_key THEN
      INSERT INTO database_sync_changes (table_name,operation,key_data,row_data)
      VALUES (TG_TABLE_NAME,'delete',old_primary_key,NULL)
      ON CONFLICT (table_name,key_data) DO UPDATE SET
        id=EXCLUDED.id,operation='delete',row_data=NULL,changed_at=NOW();
    END IF;
  END IF;

  INSERT INTO database_sync_changes (table_name,operation,key_data,row_data)
  VALUES (TG_TABLE_NAME,CASE WHEN TG_OP='DELETE' THEN 'delete' ELSE 'upsert' END,primary_key,
          CASE WHEN TG_OP='DELETE' THEN NULL ELSE source_row END)
  ON CONFLICT (table_name,key_data) DO UPDATE SET
    id=EXCLUDED.id,
    operation=EXCLUDED.operation,
    row_data=EXCLUDED.row_data,
    changed_at=NOW();

  IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.compute_is_fully_scanned(p_tmdb_status text, p_metadata_status text, p_metadata_checked_at timestamp with time zone, p_apbugall_status text, p_kp_status text, p_shikimori_status text, p_myanimelist_status text)
 RETURNS boolean
 LANGUAGE sql
 IMMUTABLE
AS $function$
  SELECT
    COALESCE(p_tmdb_status IN ('done', 'ignored'), false)
    AND COALESCE(p_metadata_status IN ('ok', 'fallback'), false)
    AND p_metadata_checked_at IS NOT NULL
    AND COALESCE(p_apbugall_status IN ('done', 'not_found', 'ignored'), false)
    AND COALESCE(p_kp_status IN ('done', 'not_found', 'ignored'), false)
    AND COALESCE(p_shikimori_status IN ('done', 'ignored'), false)
    AND COALESCE(p_myanimelist_status IN ('done', 'ignored'), false);
$function$
;

CREATE OR REPLACE FUNCTION public.install_catalog_sync_triggers(p_tables text[])
 RETURNS integer
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
  target_table TEXT;
  trigger_arguments TEXT;
  installed INTEGER := 0;
BEGIN
  IF p_tables IS NULL OR array_length(p_tables, 1) IS NULL THEN
    RAISE EXCEPTION 'install_catalog_sync_triggers requires a non-empty table array';
  END IF;

  FOREACH target_table IN ARRAY p_tables LOOP
    IF to_regclass(format('public.%I', target_table)) IS NULL THEN
      RAISE EXCEPTION 'Sync table public.% does not exist', target_table;
    END IF;

    SELECT string_agg(quote_literal(a.attname), ',' ORDER BY k.ord)
      INTO trigger_arguments
      FROM pg_index i
      JOIN unnest(i.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum
     WHERE i.indrelid = format('public.%I', target_table)::regclass
       AND i.indisprimary;

    IF trigger_arguments IS NULL THEN
      RAISE EXCEPTION 'Sync table public.% has no primary key', target_table;
    END IF;

    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger t
       WHERE t.tgrelid = format('public.%I', target_table)::regclass
         AND t.tgname = 'trg_catalog_sync_capture'
         AND NOT t.tgisinternal
    ) THEN
      EXECUTE format(
        'CREATE TRIGGER trg_catalog_sync_capture AFTER INSERT OR UPDATE OR DELETE ON public.%I FOR EACH ROW EXECUTE FUNCTION capture_catalog_sync_change(%s)',
        target_table,
        trigger_arguments
      );
      installed := installed + 1;
    END IF;
  END LOOP;
  RETURN installed;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.install_database_sync_triggers()
 RETURNS integer
 LANGUAGE plpgsql
AS $function$
DECLARE
  target RECORD;
  trigger_arguments TEXT;
  installed INTEGER := 0;
BEGIN
  FOR target IN
    SELECT n.nspname AS schema_name,c.relname AS table_name,
           array_agg(a.attname ORDER BY key_column.ord) AS primary_key
      FROM pg_class c
      JOIN pg_namespace n ON n.oid=c.relnamespace
      JOIN pg_index i ON i.indrelid=c.oid AND i.indisprimary
      JOIN unnest(i.indkey) WITH ORDINALITY AS key_column(attnum,ord) ON TRUE
      JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum=key_column.attnum
     WHERE n.nspname='public' AND c.relkind IN ('r','p')
       AND c.relname = ANY(ARRAY[
         'titles','seasons','episodes','cast_crew','movie_cast','skip_timestamps','skip_timestamp_cuts'
       ])
     GROUP BY n.nspname,c.relname
  LOOP
    IF NOT EXISTS (
      SELECT 1 FROM pg_trigger t
       WHERE t.tgrelid=format('%I.%I',target.schema_name,target.table_name)::regclass
         AND t.tgname='trg_capture_database_sync_change' AND NOT t.tgisinternal
    ) THEN
      SELECT string_agg(quote_literal(column_name),',') INTO trigger_arguments
        FROM unnest(target.primary_key) AS column_name;
      EXECUTE format(
        'CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR UPDATE OR DELETE ON %I.%I FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change(%s)',
        target.schema_name,target.table_name,trigger_arguments
      );
      installed := installed + 1;
    END IF;
  END LOOP;
  RETURN installed;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.normalize_imdb_rating()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'UPDATE'
     AND OLD.imdb_id IS NOT NULL AND OLD.imdb_id <> ''
     AND NEW.imdb_id IS DISTINCT FROM OLD.imdb_id THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  END IF;

  IF NEW.imdb_id IS NULL OR NEW.imdb_id = '' THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  ELSIF NEW.rating_imdb IS NOT NULL AND COALESCE(NEW.votes_imdb, 0) <= 0 THEN
    NEW.rating_imdb := NULL;
    NEW.votes_imdb := NULL;
    NEW.omdb_ratings := NULL;
  END IF;

  IF TG_OP = 'UPDATE'
     AND OLD.kp_id IS NOT NULL AND OLD.kp_id > 0
     AND NEW.kp_id IS DISTINCT FROM OLD.kp_id THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  END IF;

  IF NEW.kp_id IS NULL OR NEW.kp_id <= 0 THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  ELSIF NEW.rating_kp IS NOT NULL AND COALESCE(NEW.votes_kp, 0) <= 0 THEN
    NEW.rating_kp := NULL;
    NEW.votes_kp := NULL;
  END IF;

  IF NEW.rating_tmdb IS NOT NULL AND NEW.rating_tmdb <= 0 THEN
    NEW.rating_tmdb := NULL;
  END IF;

  RETURN NEW;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.prevent_duplicate_external_ids()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

  IF TG_OP = 'INSERT' THEN
    IF NEW.kp_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM titles
      WHERE kp_id = NEW.kp_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.kp_id := NULL;
      NEW.kp_status := 'conflict';
      NEW.mapping_status := 'conflict';
      NEW.mapping_conflict := 'duplicate_kp';
      NEW.rating_kp := NULL;
      NEW.votes_kp := NULL;
    END IF;

    IF NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> '' AND EXISTS (
      SELECT 1 FROM titles
      WHERE imdb_id = NEW.imdb_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.imdb_id := NULL;
      NEW.rating_imdb := NULL;
      NEW.votes_imdb := NULL;
      NEW.omdb_ratings := NULL;
    END IF;
  ELSIF TG_OP = 'UPDATE' THEN
    IF NEW.kp_id IS DISTINCT FROM OLD.kp_id AND NEW.kp_id IS NOT NULL AND EXISTS (
      SELECT 1 FROM titles
      WHERE kp_id = NEW.kp_id
        AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
    ) THEN
      NEW.kp_id := NULL;
      NEW.kp_status := 'conflict';
      NEW.mapping_status := 'conflict';
      NEW.mapping_conflict := 'duplicate_kp';
      NEW.rating_kp := NULL;
      NEW.votes_kp := NULL;
    END IF;

    IF NEW.imdb_id IS DISTINCT FROM OLD.imdb_id
       AND NEW.imdb_id IS NOT NULL AND NEW.imdb_id <> ''
       AND EXISTS (
         SELECT 1 FROM titles
         WHERE imdb_id = NEW.imdb_id
           AND (id, media_type) IS DISTINCT FROM (NEW.id, NEW.media_type)
       ) THEN
      NEW.imdb_id := NULL;
      NEW.rating_imdb := NULL;
      NEW.votes_imdb := NULL;
      NEW.omdb_ratings := NULL;
    END IF;
  END IF;

  RETURN NEW;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.record_provider_media_response(p_provider text, p_tmdb_id integer, p_season integer, p_episode integer, p_remaining integer, p_limit integer, p_reset_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
  v_season INTEGER := COALESCE(p_season, 0);
  v_episode INTEGER := COALESCE(p_episode, 0);
BEGIN
  INSERT INTO provider_usage_media (
    provider, tmdb_id, season_number, episode_number, day,
    requests, remaining, request_limit, reset_at, updated_at
  )
  VALUES (
    p_provider, p_tmdb_id, v_season, v_episode, v_day,
    1, p_remaining, p_limit, p_reset_at, NOW()
  )
  ON CONFLICT (provider, tmdb_id, season_number, episode_number, day) DO UPDATE SET
    requests = CASE
      WHEN EXCLUDED.remaining IS NOT NULL AND EXCLUDED.request_limit IS NOT NULL
      THEN GREATEST(provider_usage_media.requests, GREATEST(0, EXCLUDED.request_limit - EXCLUDED.remaining))
      ELSE provider_usage_media.requests + 1
    END,
    remaining = COALESCE(EXCLUDED.remaining, provider_usage_media.remaining),
    request_limit = COALESCE(EXCLUDED.request_limit, provider_usage_media.request_limit),
    reset_at = COALESCE(EXCLUDED.reset_at, provider_usage_media.reset_at),
    updated_at = NOW();
END;
$function$
;

CREATE OR REPLACE FUNCTION public.record_provider_response(p_provider text, p_remaining integer, p_limit integer, p_reset_at timestamp with time zone)
 RETURNS void
 LANGUAGE plpgsql
AS $function$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
BEGIN
  INSERT INTO provider_usage (provider, day, requests, remaining, request_limit, reset_at, updated_at)
  VALUES (p_provider, v_day, 0, p_remaining, p_limit, p_reset_at, NOW())
  ON CONFLICT (provider, day) DO UPDATE SET
    remaining = COALESCE(EXCLUDED.remaining, provider_usage.remaining),
    request_limit = COALESCE(EXCLUDED.request_limit, provider_usage.request_limit),
    reset_at = COALESCE(EXCLUDED.reset_at, provider_usage.reset_at),
    requests = CASE
      WHEN EXCLUDED.remaining IS NOT NULL AND EXCLUDED.request_limit IS NOT NULL
      THEN GREATEST(provider_usage.requests, GREATEST(0, EXCLUDED.request_limit - EXCLUDED.remaining))
      ELSE provider_usage.requests
    END,
    updated_at = NOW();
END;
$function$
;

CREATE OR REPLACE FUNCTION public.reserve_provider_request(p_provider text, p_background boolean, p_daily_limit integer DEFAULT NULL::integer, p_background_limit integer DEFAULT NULL::integer)
 RETURNS text
 LANGUAGE plpgsql
AS $function$
DECLARE
  v_day DATE := (NOW() AT TIME ZONE 'UTC')::date;
  v_row provider_usage%ROWTYPE;
  v_limit INTEGER;
  v_floor INTEGER;
  v_stop INTEGER;
BEGIN
  INSERT INTO provider_usage (provider, day, requests, background_requests, request_limit)
  VALUES (p_provider, v_day, 0, 0, p_daily_limit)
  ON CONFLICT (provider, day) DO NOTHING;

  SELECT * INTO v_row
  FROM provider_usage
  WHERE provider = p_provider AND day = v_day
  FOR UPDATE;

  v_limit := COALESCE(v_row.request_limit, p_daily_limit);
  v_floor := CASE WHEN p_background THEN 0.10 ELSE 0.05 END;

  IF v_limit IS NOT NULL AND v_limit > 0 THEN
    IF v_row.remaining IS NOT NULL AND v_row.remaining <= CEIL(v_limit * v_floor)::int THEN
      RETURN CASE WHEN p_background THEN 'background_exhausted' ELSE 'exhausted' END;
    END IF;

    v_stop := FLOOR(v_limit * (CASE WHEN p_background THEN 0.90 ELSE 0.95 END))::int;
    IF v_row.requests >= v_stop THEN
      RETURN CASE WHEN p_background THEN 'background_exhausted' ELSE 'exhausted' END;
    END IF;
  END IF;

  IF p_background AND p_background_limit IS NOT NULL AND v_row.background_requests >= p_background_limit THEN
    RETURN 'background_exhausted';
  END IF;

  UPDATE provider_usage
  SET requests = requests + 1,
      background_requests = background_requests + CASE WHEN p_background THEN 1 ELSE 0 END,
      request_limit = COALESCE(request_limit, p_daily_limit),
      updated_at = NOW()
  WHERE provider = p_provider AND day = v_day;

  RETURN 'ok';
END;
$function$
;

CREATE OR REPLACE FUNCTION public.set_catalog_sync_capture(p_enabled boolean)
 RETURNS integer
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
DECLARE
  target RECORD;
  enable_capture BOOLEAN := COALESCE(p_enabled, FALSE);
  changed INTEGER := 0;
BEGIN
  FOR target IN
    SELECT t.tgrelid::regclass AS relation, t.tgenabled
      FROM pg_trigger t
      JOIN pg_class c ON c.oid = t.tgrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE t.tgname = 'trg_catalog_sync_capture'
       AND NOT t.tgisinternal
       AND n.nspname = 'public'
  LOOP
    IF enable_capture AND target.tgenabled = 'D' THEN
      EXECUTE format('ALTER TABLE %s ENABLE TRIGGER trg_catalog_sync_capture', target.relation);
      changed := changed + 1;
    ELSIF NOT enable_capture AND target.tgenabled <> 'D' THEN
      EXECUTE format('ALTER TABLE %s DISABLE TRIGGER trg_catalog_sync_capture', target.relation);
      changed := changed + 1;
    END IF;
  END LOOP;
  RETURN changed;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.set_database_sync_capture(p_enabled boolean)
 RETURNS integer
 LANGUAGE plpgsql
AS $function$
DECLARE
  target RECORD;
  enable_capture BOOLEAN := COALESCE(p_enabled, FALSE);
  changed INTEGER := 0;
BEGIN
  FOR target IN
    SELECT t.tgrelid::regclass AS relation, t.tgenabled
      FROM pg_trigger t
      JOIN pg_class c ON c.oid = t.tgrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE t.tgname = 'trg_capture_database_sync_change'
       AND NOT t.tgisinternal
       AND n.nspname = 'public'
  LOOP
    IF enable_capture AND target.tgenabled = 'D' THEN
      EXECUTE format('ALTER TABLE %s ENABLE TRIGGER trg_capture_database_sync_change', target.relation);
      changed := changed + 1;
    ELSIF NOT enable_capture AND target.tgenabled <> 'D' THEN
      EXECUTE format('ALTER TABLE %s DISABLE TRIGGER trg_capture_database_sync_change', target.relation);
      changed := changed + 1;
    END IF;
  END LOOP;
  RETURN changed;
END;
$function$
;

CREATE OR REPLACE FUNCTION public.set_is_fully_scanned()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public', 'pg_temp'
AS $function$
BEGIN
  IF current_setting('kino.catalog_sync_applying', true) = 'true' THEN
    RETURN NEW;
  END IF;

  NEW.is_fully_scanned := compute_is_fully_scanned(
    NEW.tmdb_status,
    NEW.metadata_status,
    NEW.metadata_checked_at,
    NEW.apbugall_status,
    NEW.kp_status,
    NEW.shikimori_status,
    NEW.myanimelist_status
  );
  RETURN NEW;
END;
$function$
;
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.anime_fillers;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.anime_fillers FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.anime_fillers;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.anime_fillers FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.anime_mappings;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.anime_mappings FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.anime_mappings;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.anime_mappings FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.aniskip_segments;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.aniskip_segments FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.cast_crew;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.cast_crew FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.cast_crew;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.cast_crew FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.episodes;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.episodes FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.episodes;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.episodes FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.imdb_id_aliases;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.imdb_id_aliases FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.item_title_aliases;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.item_title_aliases FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.kp_collections;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.kp_collections FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.kp_external_ids;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.kp_external_ids FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.kp_persons;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.kp_persons FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.kp_season_cards;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.kp_season_cards FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.movie_cast;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.movie_cast FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('movie_id', 'media_type', 'person_id', 'profession');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.movie_cast;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.movie_cast FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.seasons;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.seasons FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.seasons;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.seasons FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.skip_timestamp_cuts;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.skip_timestamp_cuts FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.skip_timestamp_cuts;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.skip_timestamp_cuts FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.skip_timestamp_providers;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.skip_timestamp_providers FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.skip_timestamps;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.skip_timestamps FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.skip_timestamps;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.skip_timestamps FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.title_kp_rich;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.title_kp_rich FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.title_tmdb_links;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.title_tmdb_links FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.titles;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.titles FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id', 'media_type');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.titles;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.titles FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_normalize_imdb_rating ON public.titles;
CREATE TRIGGER trg_normalize_imdb_rating BEFORE INSERT OR UPDATE OF imdb_id, rating_imdb, votes_imdb, kp_id, rating_kp, votes_kp, rating_tmdb ON public.titles FOR EACH ROW EXECUTE FUNCTION normalize_imdb_rating();
DROP TRIGGER IF EXISTS trg_prevent_duplicate_external_ids ON public.titles;
CREATE TRIGGER trg_prevent_duplicate_external_ids BEFORE INSERT OR UPDATE OF kp_id, imdb_id ON public.titles FOR EACH ROW EXECUTE FUNCTION prevent_duplicate_external_ids();
DROP TRIGGER IF EXISTS trg_set_is_fully_scanned ON public.titles;
CREATE TRIGGER trg_set_is_fully_scanned BEFORE INSERT OR UPDATE OF tmdb_status, metadata_status, metadata_checked_at, apbugall_status, kp_status, shikimori_status, myanimelist_status ON public.titles FOR EACH ROW EXECUTE FUNCTION set_is_fully_scanned();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.xem_episode_mappings;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.xem_episode_mappings FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.xem_episode_mappings;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.xem_episode_mappings FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
DROP TRIGGER IF EXISTS trg_capture_database_sync_change ON public.xem_series;
CREATE TRIGGER trg_capture_database_sync_change AFTER INSERT OR DELETE OR UPDATE ON public.xem_series FOR EACH ROW EXECUTE FUNCTION capture_database_sync_change('tvdb_id');
DROP TRIGGER IF EXISTS trg_catalog_sync_block_truncate ON public.xem_series;
CREATE TRIGGER trg_catalog_sync_block_truncate BEFORE TRUNCATE ON public.xem_series FOR EACH STATEMENT EXECUTE FUNCTION block_catalog_sync_truncate();
CREATE INDEX IF NOT EXISTS idx_anime_fillers_mal ON public.anime_fillers USING btree (mal_id, episode_number);
CREATE INDEX IF NOT EXISTS idx_anime_fillers_slug ON public.anime_fillers USING btree (anime_slug, episode_number);
CREATE INDEX IF NOT EXISTS idx_database_sync_changes_order ON public.database_sync_changes USING btree (id);

-- legacy push sync is off here: its capture triggers stay disabled (daily-updater toggles them by SYNC_ENABLED)
SELECT set_database_sync_capture(FALSE);

-- ==========================================================================================================
-- KinoGo admin panel: what was changed in it, by whom (values of secrets are kept masked)
CREATE TABLE IF NOT EXISTS kg_panel_audit (
  id     BIGSERIAL PRIMARY KEY,
  at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actor  TEXT NOT NULL,
  action TEXT NOT NULL,
  target TEXT NOT NULL,
  before TEXT NOT NULL DEFAULT '',
  after  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS kg_panel_audit_at ON kg_panel_audit (at DESC);

-- KinoGo admin panel: what our workers did worth an admin's eye (the trackers' walk: logins, pauses, failures, sections
-- and cycles done), shown in the panel's journal beside its own changes. The walk keeps 90 days of it.
CREATE TABLE IF NOT EXISTS kg_events (
  id     BIGSERIAL PRIMARY KEY,
  at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  source TEXT NOT NULL,
  target TEXT NOT NULL DEFAULT '',
  kind   TEXT NOT NULL,
  data   JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS kg_events_at ON kg_events (at DESC);

-- ==========================================================================================================
-- KinoGo: our workers' small state (the trackers' walk positions, their sessions' cookies, pauses), by key.
-- Not catalog data: catalog-sync and the public dump leave it out.
CREATE TABLE IF NOT EXISTS kg_kv (
  key        TEXT PRIMARY KEY,
  value      JSONB       NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ==========================================================================================================
-- KinoGo servers' calls, as kino-db's Supabase answered them (supabase/migrations there): the trackers' releases, the
-- torrents' tracks, the tracks and live seeders the servers hand in. Served by /api/v1/kinogo/rpc/<name> with a
-- server's API key; the work is here, in schema kg. Each step changes nothing when it is there already.

CREATE SCHEMA IF NOT EXISTS kg;

-- ── helpers ──────────────────────────────────────────────────────────────────────────────────────────────────────

-- the text searched: lower case, ё as е (as the walk's search column)
CREATE OR REPLACE FUNCTION kg.norm(s text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$ SELECT replace(lower(coalesce(s, '')), 'ё', 'е') $$;

-- free text as a query: every word, as a word's start ('дюна' finds 'Дюна:'); null: no word
CREATE OR REPLACE FUNCTION kg.tsq(q text) RETURNS tsquery
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
  SELECT CASE WHEN count(*) = 0 THEN NULL
    ELSE to_tsquery('simple', string_agg(quote_literal(w) || ':*', ' & ')) END
  FROM regexp_split_to_table(kg.norm(left(q, 200)), '[^[:alnum:]]+') AS w
  WHERE w <> ''
$$;

-- a JSON value as text, a whole number, a number, a flag ('' / 0 / false: none, or not one)
CREATE OR REPLACE FUNCTION kg.t(v jsonb) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
  SELECT CASE WHEN jsonb_typeof(v) IN ('string', 'number', 'boolean') THEN v #>> '{}' ELSE '' END
$$;
CREATE OR REPLACE FUNCTION kg.i(v jsonb) RETURNS bigint
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
  SELECT CASE jsonb_typeof(v)
    WHEN 'number' THEN trunc((v #>> '{}')::numeric)::bigint
    WHEN 'string' THEN CASE WHEN v #>> '{}' ~ '^-?[0-9]{1,18}$' THEN (v #>> '{}')::bigint ELSE 0 END
    ELSE 0 END
$$;
CREATE OR REPLACE FUNCTION kg.f(v jsonb) RETURNS double precision
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
  SELECT CASE jsonb_typeof(v) WHEN 'number' THEN (v #>> '{}')::double precision ELSE 0 END
$$;
CREATE OR REPLACE FUNCTION kg.b(v jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$ SELECT coalesce(v = 'true'::jsonb, false) $$;
-- a JSON array's elements with their places (none: not an array)
CREATE OR REPLACE FUNCTION kg.arr(v jsonb) RETURNS TABLE (e jsonb, ord integer)
LANGUAGE sql IMMUTABLE PARALLEL SAFE SET search_path = '' AS $$
  SELECT x.e, (x.n - 1)::integer FROM jsonb_array_elements(CASE WHEN jsonb_typeof(v) = 'array' THEN v ELSE '[]' END)
    WITH ORDINALITY AS x(e, n)
$$;

-- ── the tracks as JSON (torrserver's Probe) ──────────────────────────────────────────────────────────────────────

CREATE OR REPLACE FUNCTION kg.track_json(t public.probe_tracks) RETURNS jsonb
LANGUAGE sql IMMUTABLE SET search_path = '' AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('n', t.n, 'lang', nullif(t.lang, ''), 'title', nullif(t.title, ''),
    'voice', nullif(t.voice, ''), 'codec', nullif(t.codec, ''), 'channels', nullif(t.channels, 0), 'kbps', nullif(t.kbps, 0),
    'profile', nullif(t.profile, ''), 'default', CASE WHEN t.dflt THEN true END, 'file', CASE WHEN t.file THEN true END,
    'forced', CASE WHEN t.forced THEN true END))
$$;

CREATE OR REPLACE FUNCTION kg.probe_json(h text) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT jsonb_strip_nulls(jsonb_build_object('hash', p.hash, 'file', nullif(p.file, ''), 'clpi', CASE WHEN p.clpi THEN true END,
    'duration', nullif(p.duration, 0), 'video', nullif(p.video, ''), 'at', p.at, 'videos', nullif(p.videos, 0),
    'seasons', jsonb_build_array(p.season_from, p.season_to), 'episodes', jsonb_build_array(p.episode_from, p.episode_to),
    'ep_count', nullif(p.episodes, 0)))
    || jsonb_build_object(
    'audio', coalesce((SELECT jsonb_agg(kg.track_json(t) ORDER BY t.ord) FROM probe_tracks t WHERE t.hash = p.hash AND t.kind = 'audio'), '[]'),
    'subs', coalesce((SELECT jsonb_agg(kg.track_json(t) ORDER BY t.ord) FROM probe_tracks t WHERE t.hash = p.hash AND t.kind = 'sub'), '[]'))
  FROM probes p WHERE p.hash = h
$$;

-- a page of tracks ([Probe]) and the refs pointing at them ({sha1: hash}) -> how many (the inbox worker's)
CREATE OR REPLACE FUNCTION kg.probes_publish(p jsonb, p_refs jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path = public AS $$
DECLARE
  n integer;
BEGIN
  INSERT INTO probes (hash, file, clpi, duration, video, at, videos, season_from, season_to, episode_from, episode_to, episodes)
  SELECT DISTINCT ON (lower(kg.t(a.e->'hash'))) lower(kg.t(a.e->'hash')), kg.t(a.e->'file'), kg.b(a.e->'clpi'),
    kg.f(a.e->'duration'), kg.t(a.e->'video'), kg.i(a.e->'at'), kg.i(a.e->'videos'),
    kg.i(a.e->'seasons'->0), kg.i(a.e->'seasons'->1), kg.i(a.e->'episodes'->0), kg.i(a.e->'episodes'->1),
    kg.i(a.e->'ep_count')
  FROM kg.arr(p) a WHERE lower(kg.t(a.e->'hash')) ~ '^[0-9a-f]{40}$'
  ON CONFLICT (hash) DO UPDATE SET file = excluded.file, clpi = excluded.clpi, duration = excluded.duration,
    video = excluded.video, at = excluded.at, videos = excluded.videos, season_from = excluded.season_from,
    season_to = excluded.season_to, episode_from = excluded.episode_from, episode_to = excluded.episode_to,
    episodes = excluded.episodes;
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM probe_tracks WHERE hash IN (SELECT lower(kg.t(a.e->'hash')) FROM kg.arr(p) a);
  INSERT INTO probe_tracks (hash, kind, ord, n, lang, title, voice, codec, channels, kbps, profile, dflt, file, forced)
  SELECT lower(kg.t(a.e->'hash')), k.kind, x.ord, kg.i(x.e->'n'), kg.t(x.e->'lang'), kg.t(x.e->'title'),
    kg.t(x.e->'voice'), kg.t(x.e->'codec'), kg.i(x.e->'channels'), kg.i(x.e->'kbps'), kg.t(x.e->'profile'),
    kg.b(x.e->'default'), kg.b(x.e->'file'), kg.b(x.e->'forced')
  FROM kg.arr(p) a, LATERAL (VALUES ('audio', a.e->'audio'), ('sub', a.e->'subs')) k(kind, v), kg.arr(k.v) x
  WHERE lower(kg.t(a.e->'hash')) ~ '^[0-9a-f]{40}$'
  ON CONFLICT DO NOTHING;
  INSERT INTO probe_refs (ref, hash)
  SELECT lower(e.key), lower(kg.t(e.value)) FROM jsonb_each(CASE WHEN jsonb_typeof(p_refs) = 'object' THEN p_refs ELSE '{}' END) e
  WHERE lower(e.key) ~ '^[0-9a-f]{40}$' AND EXISTS (SELECT 1 FROM probes p WHERE p.hash = lower(kg.t(e.value)))
  ON CONFLICT (ref) DO UPDATE SET hash = excluded.hash;
  RETURN n;
END $$;

-- ── what a KinoGo server reads ───────────────────────────────────────────────────────────────────────────────────

-- a tracker's releases with every word of the text, the most seeded first
CREATE OR REPLACE FUNCTION kg.rel_search(p_tracker text, p_q text, p_limit integer DEFAULT 300)
RETURNS TABLE (tracker text, ref text, title text, details text, magnet text, infohash text, cat text, size bigint,
  seeders integer, leechers integer, grabs integer, date bigint, extra text, first_seen bigint, updated bigint)
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT r.tracker, r.ref, r.title, r.details, r.magnet, r.infohash, r.cat, r.size, r.seeders, r.leechers, r.grabs,
    r.date, r.extra, r.first_seen, r.updated
  FROM releases r
  WHERE r.tracker = p_tracker AND r.tsv @@ kg.tsq(p_q)
  ORDER BY r.seeders DESC
  LIMIT least(greatest(coalesce(p_limit, 300), 1), 500)
$$;

-- the tracks of torrents (hashes) and releases (sha1 of refs) -> {"hash": {hash: Probe}, "ref": {sha1: Probe}}
CREATE OR REPLACE FUNCTION kg.probes_get(p_hashes text[], p_refs text[]) RETURNS jsonb
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT jsonb_build_object(
    'hash', coalesce((SELECT jsonb_object_agg(p.hash, kg.probe_json(p.hash)) FROM probes p
      WHERE p.hash = ANY ((coalesce(p_hashes, '{}'::text[]))[1:1000])), '{}'::jsonb),
    'ref', coalesce((SELECT jsonb_object_agg(r.ref, kg.probe_json(r.hash)) FROM probe_refs r JOIN probes p ON p.hash = r.hash
      WHERE r.ref = ANY ((coalesce(p_refs, '{}'::text[]))[1:1000])), '{}'::jsonb))
$$;

-- releases whose tracks nobody read yet, for a server's tracks walk: of the trackers given, with a hash, 3 seeders or
-- more and 300 MB or more, the most seeded first after the cursor (seeders, infohash)
CREATE OR REPLACE FUNCTION kg.rel_unprobed(p_trackers text[], p_seeders integer, p_hash text, p_limit integer DEFAULT 100)
RETURNS TABLE (tracker text, ref text, title text, magnet text, infohash text, seeders integer)
LANGUAGE sql STABLE SET search_path = public AS $$
  SELECT r.tracker, r.ref, r.title, r.magnet, r.infohash, r.seeders
  FROM releases r
  WHERE r.infohash <> '' AND r.tracker = ANY(p_trackers) AND r.seeders >= 3 AND r.size >= 314572800
    AND (r.seeders < p_seeders OR (r.seeders = p_seeders AND r.infohash > coalesce(p_hash, '')))
    AND NOT EXISTS (SELECT 1 FROM probes p WHERE p.hash = r.infohash)
  ORDER BY r.seeders DESC, r.infohash
  LIMIT least(greatest(coalesce(p_limit, 100), 1), 500)
$$;

-- each tracker's releases, kept as they change (counting two million rows takes half a second)
CREATE TABLE IF NOT EXISTS kg.rel_counts (
  tracker text PRIMARY KEY,
  n       bigint NOT NULL DEFAULT 0
);

CREATE OR REPLACE FUNCTION kg.rel_counts_ins() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  INSERT INTO kg.rel_counts AS c (tracker, n) SELECT tracker, count(*) FROM new_rows GROUP BY tracker
    ON CONFLICT (tracker) DO UPDATE SET n = c.n + excluded.n;
  RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION kg.rel_counts_del() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  UPDATE kg.rel_counts c SET n = greatest(0, c.n - d.n) FROM (SELECT tracker, count(*) AS n FROM old_rows GROUP BY tracker) d
    WHERE c.tracker = d.tracker;
  RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION kg.rel_counts_truncate() RETURNS trigger
LANGUAGE plpgsql SET search_path = '' AS $$
BEGIN
  DELETE FROM kg.rel_counts;
  RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS rel_counts_ins ON public.releases;
CREATE TRIGGER rel_counts_ins AFTER INSERT ON public.releases REFERENCING NEW TABLE AS new_rows
  FOR EACH STATEMENT EXECUTE FUNCTION kg.rel_counts_ins();
DROP TRIGGER IF EXISTS rel_counts_del ON public.releases;
CREATE TRIGGER rel_counts_del AFTER DELETE ON public.releases REFERENCING OLD TABLE AS old_rows
  FOR EACH STATEMENT EXECUTE FUNCTION kg.rel_counts_del();
DROP TRIGGER IF EXISTS rel_counts_truncate ON public.releases;
CREATE TRIGGER rel_counts_truncate AFTER TRUNCATE ON public.releases
  FOR EACH STATEMENT EXECUTE FUNCTION kg.rel_counts_truncate();

-- counted once, under a lock that holds writes off while it is (the triggers keep it from then on)
LOCK TABLE public.releases IN SHARE MODE;
DELETE FROM kg.rel_counts;
INSERT INTO kg.rel_counts (tracker, n) SELECT tracker, count(*) FROM public.releases GROUP BY tracker;

CREATE OR REPLACE FUNCTION kg.rel_counts() RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT coalesce(jsonb_object_agg(c.tracker, c.n), '{}') FROM kg.rel_counts c WHERE c.n > 0
$$;

-- the tracks kept: torrents with them, their sound and subtitle tracks
CREATE OR REPLACE FUNCTION kg.probes_counts() RETURNS jsonb
LANGUAGE sql STABLE SET search_path = '' AS $$
  SELECT jsonb_build_object('probes', (SELECT count(*) FROM public.probes),
    'audio', (SELECT count(*) FROM public.probe_tracks WHERE kind = 'audio'),
    'subs', (SELECT count(*) FROM public.probe_tracks WHERE kind = 'sub'))
$$;

-- ── what a KinoGo server hands in (its key's owner: p_user) ─────────────────────────────────────────────────────

-- the tracks it read (false: refused — its shape, the queue full, or too many from that server)
CREATE OR REPLACE FUNCTION kg.submit_probe(p_user bigint, p_body jsonb) RETURNS boolean
LANGUAGE plpgsql SET search_path = public AS $$
BEGIN
  IF p_user IS NULL OR p_body IS NULL OR jsonb_typeof(p_body) <> 'object' OR octet_length(p_body::text) > 4000000
    OR coalesce(p_body->>'hash', '') !~ '^[0-9a-fA-F]{40}$' OR p_body->'probe' IS NULL THEN
    RETURN false;
  END IF;
  IF (SELECT count(*) FROM probe_inbox) >= 50000
    OR (SELECT count(*) FROM probe_inbox i WHERE i.user_id = p_user AND i.at > now() - interval '1 hour') >= 2000 THEN
    RETURN false;
  END IF;
  INSERT INTO probe_inbox (user_id, body) VALUES (p_user, p_body);
  RETURN true;
END $$;

-- who sent how many live seeders (the hourly cap; the panel's queue), a day kept
CREATE TABLE IF NOT EXISTS kg.seed_log (
  user_id bigint      NOT NULL,
  at      timestamptz NOT NULL DEFAULT now(),
  n       integer     NOT NULL,
  done    integer     NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS seed_log_user_at ON kg.seed_log (user_id, at);
CREATE INDEX IF NOT EXISTS seed_log_at ON kg.seed_log (at);

-- p_rows: [{"tracker": "rutracker", "ref": "6543210", "seeders": 12, "leechers": 3}, …] -> the releases updated (0:
-- none known or none changed; -1: refused, malformed or too many). Only releases the table has, only when the
-- numbers changed; a batch at most 1000, a server at most 30000 rows an hour.
CREATE OR REPLACE FUNCTION kg.submit_seeds(p_user bigint, p_rows jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  k integer;
  done integer;
BEGIN
  IF p_user IS NULL OR p_rows IS NULL OR jsonb_typeof(p_rows) <> 'array' THEN
    RETURN -1;
  END IF;
  k := jsonb_array_length(p_rows);
  IF k = 0 THEN
    RETURN 0;
  END IF;
  IF k > 1000 OR (SELECT coalesce(sum(l.n), 0) FROM kg.seed_log l WHERE l.user_id = p_user AND l.at > now() - interval '1 hour') + k > 30000 THEN
    RETURN -1;
  END IF;
  DELETE FROM kg.seed_log l WHERE l.at < now() - interval '1 day';
  WITH s AS (
    SELECT DISTINCT ON (x.tracker, x.ref) x.tracker, x.ref,
      least(greatest(x.seeders, 0), 1000000) AS seeders, least(greatest(x.leechers, 0), 1000000) AS leechers
    FROM jsonb_to_recordset(p_rows) AS x(tracker text, ref text, seeders integer, leechers integer)
    WHERE x.tracker IS NOT NULL AND x.ref IS NOT NULL AND x.seeders IS NOT NULL AND x.leechers IS NOT NULL
      AND length(x.tracker) <= 40 AND length(x.ref) <= 300
  )
  UPDATE public.releases r SET seeders = s.seeders, leechers = s.leechers, updated = extract(epoch FROM now())::bigint
  FROM s WHERE r.tracker = s.tracker AND r.ref = s.ref AND (r.seeders <> s.seeders OR r.leechers <> s.leechers);
  GET DIAGNOSTICS done = ROW_COUNT;
  INSERT INTO kg.seed_log (user_id, n, done) VALUES (p_user, k, done);
  RETURN done;
END $$;


-- the tracks KinoGo servers handed in, as the inbox worker read them (the panel's counts), a week kept: who sent
-- them, when, the torrent, whether they could be read and published, whether the tables had no tracks of it yet
CREATE TABLE IF NOT EXISTS kg.probe_log (
  user_id bigint,
  at      timestamptz NOT NULL,                -- when the server sent them
  read_at timestamptz NOT NULL DEFAULT now(),
  hash    text        NOT NULL DEFAULT '',
  ok      boolean     NOT NULL,                -- false: not fit (no hash, no tracks), dropped
  fresh   boolean     NOT NULL DEFAULT false   -- a torrent with no tracks in the tables before
);
CREATE INDEX IF NOT EXISTS probe_log_at ON kg.probe_log (at);

-- ==========================================================================================================
-- Releases KinoGo servers found by live search.

-- KinoGo servers hand in the releases their live searches found (their viewers' searches cover the whole tracker; the
-- walk gets to old sections slowly): the ones the table lacks are added, so every server sees them. A release it holds
-- keeps its row: only its empty fields (details, category, size, date, info hash) are filled. A row added so is marked
-- "via":"kinogo" in extra (the panel's new releases tell it from the walk's). Seeders are submit_seeds' business.
-- Nothing private comes in: no magnet but a bare one made of the info hash.

CREATE TABLE IF NOT EXISTS kg.rel_submit_log (
  user_id bigint      NOT NULL,
  at      timestamptz NOT NULL DEFAULT now(),
  n       integer     NOT NULL,
  added   integer     NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS rel_submit_log_user_at ON kg.rel_submit_log (user_id, at);
CREATE INDEX IF NOT EXISTS rel_submit_log_at ON kg.rel_submit_log (at);

-- p_rows: [{tracker, ref, title, details, infohash, cat, size, seeders, leechers, grabs, date, extra}] (extra: an
-- object of strings) -> the rows added; -1: refused (not an array, over 1000 rows, over 50000 an hour a server)
CREATE OR REPLACE FUNCTION kg.submit_releases(p_user bigint, p_rows jsonb) RETURNS integer
LANGUAGE plpgsql SET search_path = '' AS $$
DECLARE
  k integer;
  added integer;
  now_s bigint := extract(epoch FROM now())::bigint;
BEGIN
  IF p_user IS NULL OR p_rows IS NULL OR jsonb_typeof(p_rows) <> 'array' THEN
    RETURN -1;
  END IF;
  k := jsonb_array_length(p_rows);
  IF k = 0 THEN
    RETURN 0;
  END IF;
  IF k > 1000 OR (SELECT coalesce(sum(l.n), 0) FROM kg.rel_submit_log l
                   WHERE l.user_id = p_user AND l.at > now() - interval '1 hour') + k > 50000 THEN
    RETURN -1;
  END IF;
  DELETE FROM kg.rel_submit_log l WHERE l.at < now() - interval '7 days';
  WITH x AS (
    SELECT DISTINCT ON (r.tracker, r.ref)
      r.tracker, r.ref, btrim(r.title) AS title, coalesce(r.details, '') AS details,
      CASE WHEN lower(coalesce(r.infohash, '')) ~ '^[0-9a-f]{40}$' THEN lower(r.infohash) ELSE '' END AS infohash,
      left(coalesce(r.cat, ''), 40) AS cat,
      greatest(coalesce(r.size, 0), 0) AS size,
      least(greatest(coalesce(r.seeders, 0), 0), 1000000) AS seeders,
      least(greatest(coalesce(r.leechers, 0), 0), 1000000) AS leechers,
      least(greatest(coalesce(r.grabs, 0), 0), 100000000) AS grabs,
      -- a date in the future or before the trackers were: none
      CASE WHEN r.date BETWEEN 946684800 AND now_s + 86400 THEN r.date ELSE 0 END AS date,
      CASE WHEN jsonb_typeof(r.extra) = 'object' THEN r.extra ELSE '{}'::jsonb END AS extra
    FROM jsonb_to_recordset(p_rows) AS r(tracker text, ref text, title text, details text, infohash text, cat text,
                                          size bigint, seeders integer, leechers integer, grabs integer, date bigint,
                                          extra jsonb)
    WHERE r.tracker IS NOT NULL AND r.ref IS NOT NULL AND coalesce(btrim(r.title), '') <> ''
      AND length(r.ref) <= 300 AND length(r.title) <= 1000 AND length(coalesce(r.details, '')) <= 500
      AND coalesce(r.details, '') ~ '^(https?://|$)'
      -- only trackers the table holds (the walk knows them): no new tracker names from a server
      AND EXISTS (SELECT 1 FROM kg.rel_counts c WHERE c.tracker = r.tracker AND c.n > 0)
  ), ins AS (
    INSERT INTO public.releases AS t
      (tracker, ref, title, search, details, magnet, infohash, cat, size, seeders, leechers, grabs, date, extra,
       first_seen, updated)
    SELECT x.tracker, x.ref, x.title, replace(lower(x.title), 'ё', 'е'), x.details,
      CASE WHEN x.infohash <> '' THEN 'magnet:?xt=urn:btih:' || x.infohash ELSE '' END, x.infohash, x.cat, x.size,
      x.seeders, x.leechers, x.grabs, x.date,
      (SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each_text(x.extra || '{"via":"kinogo"}'::jsonb) e)::text,
      now_s, now_s
    FROM x
    ON CONFLICT (tracker, ref) DO UPDATE SET
      details  = CASE WHEN t.details = '' THEN excluded.details ELSE t.details END,
      magnet   = CASE WHEN t.magnet = '' THEN excluded.magnet ELSE t.magnet END,
      infohash = CASE WHEN t.infohash = '' THEN excluded.infohash ELSE t.infohash END,
      cat      = CASE WHEN t.cat = '' THEN excluded.cat ELSE t.cat END,
      size     = CASE WHEN t.size = 0 THEN excluded.size ELSE t.size END,
      date     = CASE WHEN t.date = 0 THEN excluded.date ELSE t.date END
    -- a row whose empty fields the server cannot fill is not touched at all
    WHERE (t.details = '' AND excluded.details <> '') OR (t.infohash = '' AND excluded.infohash <> '')
       OR (t.cat = '' AND excluded.cat <> '') OR (t.size = 0 AND excluded.size > 0)
       OR (t.date = 0 AND excluded.date > 0)
    RETURNING xmax = 0 AS fresh
  )
  SELECT count(*) FILTER (WHERE fresh) INTO added FROM ins;
  INSERT INTO kg.rel_submit_log (user_id, n, added) VALUES (p_user, k, added);
  RETURN added;
END $$;

-- The releases KinoGo servers' live search brought (kg.submit_releases writes "via": "kinogo" into extra): the
-- panel's «от KinoGo» filter and counts read them newest first through this index, not through the whole table.
-- The predicate is the text the function writes (jsonb's own spelling), so a query with the same LIKE uses it.
CREATE INDEX IF NOT EXISTS releases_kinogo ON releases (first_seen DESC) WHERE extra LIKE '%"via": "kinogo"%';

-- ==========================================================================================================
-- The walk's hash step (kinogo/crawl.py): the releases with no info hash, the newest first, through their own index;
-- a release whose page gave none (gone, no magnet) noted here and asked again a month later.

CREATE INDEX IF NOT EXISTS releases_unhashed ON releases (tracker, first_seen DESC) WHERE infohash = '';

CREATE TABLE IF NOT EXISTS kg.hash_miss (
  tracker text        NOT NULL,
  ref     text        NOT NULL,
  at      timestamptz NOT NULL DEFAULT now(),
  why     text        NOT NULL DEFAULT '',
  PRIMARY KEY (tracker, ref)
);

-- ==========================================================================================================
-- IntroDB's open daily dump (kinogo/introdb.py, ODbL 1.0: «Contains data from IntroDB (introdb.app), available under
-- the ODbL.»), laid whole when a new one comes; lib/introdb-dump.ts answers the introdb_app provider from it. A film is
-- season 0, episode 0; a part people marked as absent (segmentless.csv) has no start.
CREATE TABLE IF NOT EXISTS kg.introdb_segments (
  imdb_id          text        NOT NULL,
  season           integer     NOT NULL,
  episode          integer     NOT NULL,
  segment          text        NOT NULL CHECK (segment IN ('intro', 'recap', 'outro', 'post-credits')),
  start_ms         integer,
  end_ms           integer,
  confidence       real,
  submission_count integer,
  updated_at       timestamptz,
  PRIMARY KEY (imdb_id, season, episode, segment)
);
