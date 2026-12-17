-- A key's kind: 'user' (a person's key for the public API) or 'kinogo' (a KinoGo server's key).
-- Only 'kinogo' keys (and master keys) reach /api/v1/kinogo/* — the calls that write releases, tracks and seeders
-- every KinoGo server reads, and the TMDB proxy on the service's own key. Before this any live key did.
-- Existing keys become 'user': mark the KinoGo servers' keys in «Управление ключами» (or by SQL) after updating.
ALTER TABLE user_api_keys
  ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'user';

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'user_api_keys_kind_check') THEN
    ALTER TABLE user_api_keys ADD CONSTRAINT user_api_keys_kind_check CHECK (kind IN ('user', 'kinogo'));
  END IF;
END $$;
