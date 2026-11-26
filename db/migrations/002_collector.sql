-- Collector columns: joined_at counts real joins for the rolling 24 h join limit;
-- old_usernames keeps names the channel had, so old refs `name/45` still resolve.

ALTER TABLE channels ADD COLUMN joined_at timestamptz;
ALTER TABLE channels ADD COLUMN old_usernames text[] NOT NULL DEFAULT '{}';
