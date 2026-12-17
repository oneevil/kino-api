-- Who made a key: the person themselves (/account → «Создать ключ»: a new one replaces their earlier one) or an
-- admin (a partner's or a KinoGo server's key, «Управление ключами»: never replaced by the person's own new key).
-- Before this column an admin's key was the one with a rate_limit set (a person's own key has none) or a KinoGo one.
ALTER TABLE user_api_keys ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'self';

DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'user_api_keys_origin_check') THEN
    ALTER TABLE user_api_keys ADD CONSTRAINT user_api_keys_origin_check CHECK (origin IN ('self', 'admin'));
  END IF;
END $$;

UPDATE user_api_keys SET origin = 'admin'
WHERE origin = 'self' AND (rate_limit IS NOT NULL OR kind = 'kinogo');
