-- Initial schema: concept «База данных» verbatim (comments in English), plus the
-- card_history trigger and the single reader row. schema_migrations is created by
-- the runner (app/common/migrate.py), not here.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE channels (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind              text NOT NULL DEFAULT 'telegram',
  tg_id             bigint UNIQUE,
  access_hash       bigint,
  username          text,
  title             text,
  invite            text,              -- secret: never returned by MCP
  side              text,              -- "side": ru_state, ru_opposition, ua, us, eu, cn, ...
  status            text NOT NULL DEFAULT 'new'
                    CHECK (status IN ('new','joining','active','paused','archived','error')),
  last_collected_id bigint NOT NULL DEFAULT 0,
  last_polled_at    timestamptz,
  error             text,
  added_at          timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX channels_username_uq ON channels (lower(username)) WHERE username IS NOT NULL;

CREATE TABLE channel_groups (
  channel_id bigint NOT NULL REFERENCES channels,
  grp        text   NOT NULL,
  PRIMARY KEY (channel_id, grp)
);

CREATE TABLE readers (id int PRIMARY KEY, name text NOT NULL);   -- one row for now: (1, 'owner')

CREATE TABLE read_state (
  reader_id     int    NOT NULL REFERENCES readers,
  channel_id    bigint NOT NULL REFERENCES channels,
  read_until_id bigint NOT NULL DEFAULT 0,
  updated_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (reader_id, channel_id)
);

CREATE TABLE posts (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id       bigint NOT NULL REFERENCES channels,
  msg_id           bigint NOT NULL,
  grouped_id       bigint,
  date             timestamptz NOT NULL,
  text             text NOT NULL DEFAULT '',
  media_kind       text,
  views            int,
  forwards         int,
  views_updated_at timestamptz,
  fwd_from_chat_id bigint,
  fwd_from_msg_id  bigint,
  dup_of           bigint REFERENCES posts,
  is_ad            boolean NOT NULL DEFAULT false,
  edited_at        timestamptz,
  deleted_at       timestamptz,
  collected_at     timestamptz NOT NULL DEFAULT now(),
  tsv tsvector GENERATED ALWAYS AS
      (to_tsvector('russian', text) || to_tsvector('english', text)) STORED,
  UNIQUE (channel_id, msg_id)
);
CREATE INDEX posts_tsv_idx      ON posts USING gin (tsv);
CREATE INDEX posts_trgm_idx     ON posts USING gin (text gin_trgm_ops);
CREATE INDEX posts_ch_date_idx  ON posts (channel_id, date);
CREATE INDEX posts_grouped_idx  ON posts (channel_id, grouped_id) WHERE grouped_id IS NOT NULL;
CREATE INDEX posts_fwd_idx      ON posts (fwd_from_chat_id, fwd_from_msg_id) WHERE fwd_from_chat_id IS NOT NULL;

-- Memory ------------------------------------------------------------
CREATE TABLE cards (
  channel_id bigint REFERENCES channels,          -- NULL = _global
  text       text NOT NULL CHECK (length(text) <= 3500),
  head       text NOT NULL CHECK (length(head) <= 800),
  version    int  NOT NULL DEFAULT 1,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX cards_channel_uq ON cards (COALESCE(channel_id, 0));

CREATE TABLE card_history (                       -- filled by a trigger on UPDATE cards
  channel_id bigint, version int, text text, head text,
  replaced_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE topics (
  id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  title      text NOT NULL,
  norm       text NOT NULL UNIQUE,                 -- lower, ё→е, no punctuation
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX topics_trgm_idx ON topics USING gin (norm gin_trgm_ops);

CREATE TABLE dossier (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id   bigint REFERENCES channels,         -- NULL = _global
  topic_id     int NOT NULL REFERENCES topics,
  kind         text NOT NULL CHECK (kind IN ('entry','shift','summary','note')),
  date         date NOT NULL,
  text         text NOT NULL,
  post_id      bigint REFERENCES posts,
  covers_until date,                               -- summary only
  revoked_at   timestamptz,                        -- compaction rollback by an SSH command
  created_at   timestamptz NOT NULL DEFAULT now(),
  -- in a channel's memory every entry (except a summary) must reference a post
  CHECK (channel_id IS NULL OR kind = 'summary' OR post_id IS NOT NULL),
  CHECK ((kind = 'summary') = (covers_until IS NOT NULL)),
  CHECK (kind <> 'note' OR channel_id IS NULL)     -- note = the reader's words, _global only
);
CREATE INDEX dossier_topic_idx ON dossier (COALESCE(channel_id, 0), topic_id, date);

CREATE TABLE forecasts (
  id                 bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id         bigint NOT NULL REFERENCES channels,
  post_id            bigint NOT NULL REFERENCES posts,
  made_at            date NOT NULL,
  deadline           date NOT NULL,
  deadline_estimated boolean NOT NULL DEFAULT false,
  statement          text NOT NULL CHECK (length(statement) <= 400),
  status             text NOT NULL DEFAULT 'open' CHECK (status IN ('open','hit','miss','unclear')),
  outcome_note       text,
  outcome_url        text,
  closed_at          timestamptz
);
CREATE INDEX forecasts_open_idx ON forecasts (deadline) WHERE status = 'open';

-- Service ------------------------------------------------------------
CREATE TABLE digests (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  reader_id   int NOT NULL REFERENCES readers,
  created_at  timestamptz NOT NULL DEFAULT now(),
  scope       text,                                -- group or 'all'
  posts_count int,
  text        text NOT NULL
);

CREATE TABLE tool_calls (
  at        timestamptz NOT NULL DEFAULT now(),
  tool      text NOT NULL,
  args      jsonb,                                 -- no memory or digest texts
  ms        int,
  out_chars int,
  ok        boolean
);

CREATE TABLE state (key text PRIMARY KEY, value jsonb NOT NULL);

-- Additions to the concept SQL ----------------------------------------
-- Every UPDATE of a card keeps the replaced version in card_history.
CREATE FUNCTION card_history_keep() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  INSERT INTO card_history (channel_id, version, text, head)
  VALUES (OLD.channel_id, OLD.version, OLD.text, OLD.head);
  RETURN NEW;
END;
$$;
CREATE TRIGGER cards_history_trg BEFORE UPDATE ON cards
  FOR EACH ROW EXECUTE FUNCTION card_history_keep();

INSERT INTO readers VALUES (1, 'owner');
