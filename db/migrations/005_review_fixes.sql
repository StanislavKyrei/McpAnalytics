-- Review fixes (P5): integrity the code relied on is now held by the schema (N26, A17),
-- card length limits live only in state (A15), indexes for duplicates (A5, A6).

-- posts: (channel_id, id) is a key for the memory foreign keys; a post is never its own
-- duplicate; partial index for the dup_of lookups (MERGE, LINKS, ALSO).
ALTER TABLE posts ADD CONSTRAINT posts_channel_post_uq UNIQUE (channel_id, id);
ALTER TABLE posts ADD CONSTRAINT posts_dup_of_check CHECK (dup_of <> id);
CREATE INDEX posts_dup_idx ON posts (dup_of) WHERE dup_of IS NOT NULL;

-- norm = text without links, hashtags and emoji, whitespace collapsed: an exact copy of
-- app/collector/dedup.py _norm("text") (the emoji class holds U+2190-U+2BFF, U+20E3,
-- U+FE0F, U+200D and \U escapes; keep the two in sync). Trigram index for reprint lookup.
ALTER TABLE posts ADD COLUMN norm text GENERATED ALWAYS AS
  (btrim(regexp_replace(regexp_replace(regexp_replace(text, '(https?://|www\.|t\.me/)\S*|#\w+', ' ', 'gi'), '[←-⯿⃣️‍\U0001F000-\U0001FAFF]', '', 'g'), '\s+', ' ', 'g'))) STORED;
CREATE INDEX posts_norm_trgm_idx ON posts USING gin (norm gin_trgm_ops);

-- Memory rows of a channel reference a post of that channel (_global: channel_id NULL
-- passes, MATCH SIMPLE).
ALTER TABLE dossier ADD CONSTRAINT dossier_post_channel_fk
  FOREIGN KEY (channel_id, post_id) REFERENCES posts (channel_id, id);
ALTER TABLE forecasts ADD CONSTRAINT forecasts_post_channel_fk
  FOREIGN KEY (channel_id, post_id) REFERENCES posts (channel_id, id);

-- An open forecast has no closed_at, a closed one has it.
ALTER TABLE forecasts ADD CONSTRAINT forecasts_closed_check
  CHECK ((status = 'open') = (closed_at IS NULL));

-- A note (the reader's words) is stored once per topic.
CREATE UNIQUE INDEX dossier_note_uq ON dossier (topic_id, text) WHERE kind = 'note';

-- Card length is checked only against state.card_max / state.head_max (memory_rewrite).
ALTER TABLE cards DROP CONSTRAINT cards_text_check;
ALTER TABLE cards DROP CONSTRAINT cards_head_check;

-- One channel row per invite.
CREATE UNIQUE INDEX channels_invite_uq ON channels (invite) WHERE invite IS NOT NULL;

-- The read mark never moves back, whoever writes it.
CREATE FUNCTION read_state_forward() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.read_until_id := GREATEST(OLD.read_until_id, NEW.read_until_id);
  RETURN NEW;
END;
$$;
CREATE TRIGGER read_state_forward_trg BEFORE UPDATE ON read_state
  FOR EACH ROW EXECUTE FUNCTION read_state_forward();
