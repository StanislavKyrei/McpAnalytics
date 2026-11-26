-- Subscription: member = the account is in the channel (collect only members);
-- history_days = history depth for this channel, NULL = state.history_days.
-- Existing active and paused channels were joined, so they start as members.

ALTER TABLE channels ADD COLUMN member boolean NOT NULL DEFAULT false;
ALTER TABLE channels ADD COLUMN history_days int CHECK (history_days BETWEEN 1 AND 365);
UPDATE channels SET member = true WHERE status IN ('active', 'paused');
