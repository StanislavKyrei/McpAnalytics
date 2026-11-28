-- Memory (P7): several rows may cite one post in a topic if their texts differ. A dossier row
-- with a post is unique per channel (_global = 0), topic, post and text (md5: a btree key has
-- a size limit), whatever its kind. Replaces dossier_ref_uq (003, which had kind instead of
-- the text); an entry and a shift with the same post and text would make this file fail.

DROP INDEX dossier_ref_uq;
CREATE UNIQUE INDEX dossier_ref_text_uq
  ON dossier (COALESCE(channel_id, 0), topic_id, post_id, md5(text))
  WHERE post_id IS NOT NULL;
