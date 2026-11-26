-- Memory: repeats create no duplicates. A dossier row is unique per channel (_global = 0),
-- topic, referenced post and kind; a forecast per post and statement.

CREATE UNIQUE INDEX dossier_ref_uq ON dossier (COALESCE(channel_id, 0), topic_id, post_id, kind)
  WHERE post_id IS NOT NULL;
CREATE UNIQUE INDEX forecasts_post_statement_uq ON forecasts (post_id, statement);
