-- Read marks in Telegram (P8): the msg_id up to which the collector has marked the channel read
-- in Telegram (`channels.ReadHistoryRequest`, `app/collector/readmarks.py`). It follows the read
-- mark of reader 1 and only grows (GREATEST in the update); 0 = nothing sent yet.

ALTER TABLE channels ADD COLUMN tg_read_id bigint NOT NULL DEFAULT 0;
