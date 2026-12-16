"""Ad detection: the first version's regex (concept «What is stored and how it is marked»).

Markers: `erid` as a word, `#реклама`, «на правах рекламы», «партнёрский пост», and «реклама»
as a whole line (surrounding punctuation or emoji allowed). Talk about ads is not an ad.
"""

import re

AD_RE = re.compile(
    r"\berid\b|#реклама|на\s+правах\s+рекламы|партн[её]рский\s+пост|^[^\w\n]*реклама[^\w\n]*$",
    re.IGNORECASE | re.MULTILINE,
)


def is_ad(text: str) -> bool:
    """True if the post text carries an ad marker; also used when an edit changes the text."""
    return AD_RE.search(text) is not None
