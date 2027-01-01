"""What identifies a podcast of the Podcast Index, and when it counts as active.

The app and the scripts that choose the book bindings follow the same rules, so a podcast has the same ID everywhere.
"""
import html
import re
import time
import uuid

#: Namespace of the open rule that derives a podcast:guid from the feed address.
GUID_NAMESPACE = uuid.UUID('ead4c236-bf58-58c6-a2c6-a6b28d128cb6')
#: A podcast with fewer episodes is not active.
MINIMUM_EPISODES = 3
#: A podcast is active for this long after its newest episode.
ACTIVE_SECONDS = 365 * 24 * 3600
#: A longer GUID is an accident. The app counts the same units of UTF-16.
GUID_LIMIT = 200
#: The columns of the Podcast Index with the categories of a podcast.
CATEGORY_COLUMNS = [f'category{n}' for n in range(1, 11)]
#: The bindings a book can have. The numbers between them belonged to bindings that are gone and stay free.
BINDINGS = [n for n in range(1, 43) if n not in {9, 14, 17, 18, 28, 30, 31, 35, 37}]
#: Code of ISO 639 for a podcast that names no usable language.
UNDETERMINED = 'und'
#: Old codes, codes with three letters, country codes and names that feeds use, with the usual code of the language.
LANGUAGE_ALIASES = {
    alias: code for code, aliases in {
        'ar': 'ara', 'da': 'dan', 'de': 'deu ger german', 'el': 'ell gre gr', 'en': 'eng english', 'es': 'spa sp spanish',
        'fi': 'fin', 'fr': 'fra fre french français', 'he': 'heb iw', 'hi': 'hin', 'hr': 'hrv', 'id': 'ind in indonesi',
        'it': 'ita', 'ja': 'jpn jp', 'jv': 'jw', 'ko': 'kor', 'nl': 'nld dut', 'no': 'nor nb nn norsk norwegia',
        'pl': 'pol', 'pt': 'por', 'ru': 'rus', 'sv': 'swe', 'ti': 'tigrinya', 'tl': 'tgl fil tagalog', 'tr': 'tur',
        'uk': 'ukr ua', 'vi': 'vie vn', 'yi': 'ji', 'zh': 'zho chi cmn', UNDETERMINED: 'mul zxx'}.items()
    for alias in aliases.split()}


def plain_text(text):
    """Returns the text without HTML tags and entities, with single spaces."""
    # Many texts were escaped twice, so each of the two layers can bring tags to light.
    for _ in range(2):
        text = re.sub(r'<[^>]*>', ' ', html.unescape(text))
    return ' '.join(text.split())


def feed_key(url):
    """Returns what two spellings of a feed address have in common. The app has the same rule."""
    return re.sub(r'^[^:/?#]*://', '', url.strip()).rstrip('/')


def podcast_id(guid, url):
    """Returns the podcast:guid, or derives it from the feed address when the feed has none that can be used.

    The app has the same rule, except that it keeps control characters as well. No file could carry those.
    """
    own = (guid or '').strip().lower()
    if own and len(own.encode('utf-16-le')) <= 2 * GUID_LIMIT and not re.search(r'[\x00-\x1f\x7f-\x9f]', own):
        return own
    return str(uuid.uuid5(GUID_NAMESPACE, feed_key(url)))


def language_code(text):
    """Returns the language code without region for the language of a feed, or UNDETERMINED when it names none."""
    found = re.match(r'[^\W\d_]+', (text or '').strip().lower())
    word = found.group() if found else ''
    if word in LANGUAGE_ALIASES:
        return LANGUAGE_ALIASES[word]
    return word if re.fullmatch('[a-z]{2,3}', word) else UNDETERMINED


def latest_update(database):
    """Returns the time of the newest feed update that is not in the future, or None.

    It counts as "now", so that the same database always gives the same result, and no wrong date can move it.
    """
    return database.execute('SELECT max(lastUpdate) FROM podcasts WHERE lastUpdate <= ?', (int(time.time()),)).fetchone()[0]
