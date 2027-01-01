"""Lists the feed addresses that everybody can find, so the app can prove that sharing one gives nothing away.

The app must not ask a server about an address, and it does not need the addresses themselves. So the list has only
shortened hashes, split into files by their first two digits, and the app loads the few files it needs.
"""
import hashlib
import re
import urllib.parse

from podcast_rules import feed_key

#: Bytes of the SHA-256. Among five million addresses, a private one is taken for public with a probability of 3 in 10^13.
FINGERPRINT_BYTES = 8
#: The first byte is the name of the file. One of 256 files has 20,000 addresses, so loading it tells little about one feed.
#: All files of a shelf together can tell whether it is a known one, so the app loads no file at the moment a feed is added.
ENTRY_BYTES = FINGERPRINT_BYTES - 1
ADDRESS_LIMIT = 4096
#: An address that the app takes over letter by letter. It writes all others in its own way and would not find them.
#: A name or a password in front of the host does not fit either.
PLAIN = re.compile(r'''https?://[a-z0-9._-]+(:[0-9]+)?([/?]([a-z0-9._~!$&'()*+,;=:@/?-]|%[0-9a-f]{2})*)?(\#([a-z0-9._~!$&'()*+,;=:@/?-]|%[0-9a-f]{2})*)?''',
                   re.IGNORECASE | re.ASCII)
#: Some people submit the address made for them alone. What looks like that proves nothing, and the owner decides. The rules
#: are those of the app, except for the one about words that look like a key: half of all feeds have one.
#: A new rule here also ends the proofs that installed apps have, once they read the next list. A podcast that is already
#: shared stays so until its owner says no, or a new version of the app closes the address. The rules read a decoded address without its port.
#: These services make an address for each paying listener. The app closes them and the owner cannot correct that, so only what
#: is certainly personal belongs here.
PAID = re.compile(r"""([^/?#]*\.)?(
    (patreon\.com|supportingcast\.(fm|co|cc)|supercast\.(com|tech)|memberful(content)?\.com|steadyhq\.com|steady\.page|access\.acast\.com
        |subscribers\.transistor\.fm|listenlater\.fm)([/?#]|$)
    |substack\.com/(.*/)?private/|(redcircle\.com|podcache\.net)/(.*/)?pf/|pinecast\.com/feed/(.*/)?sub/
    |feed\.pod\.co/[^/?#]+/[^/?#]|npr\.org/.*[?&]uid=|my\.slate\.com/subscriptions/)""",
                  re.IGNORECASE | re.ASCII | re.VERBOSE | re.DOTALL)
#: These can be personal, but open podcasts have them as well, so the app asks the owner. `atp.fm/rss/public` is the open feed there.
UNCERTAIN = re.compile(r'([^/?#]*\.)?(castos\.com/.*[?&]uuid=|rss\.stratechery\.com([/?#]|$)|atp\.fm/rss/(?!public/?([?#]|$))|mysteriousuniverse\.org/feed/mu)',
                       re.IGNORECASE | re.ASCII | re.DOTALL)
#: These have open and personal addresses that look the same. Only what Apple lists is certainly open.
MIXED = re.compile(r'([^/?#]*\.)?(helloaudio\.fm|mysoundwise\.com|connectpal\.com)([/?#]|$)', re.IGNORECASE | re.ASCII)
WORDS = re.compile(r'(?<![a-z0-9])(private|premium|members?|subscribers?|patrons?|supporters?|tokens?|secret|auth|plus)(?![a-z0-9])',
                   re.IGNORECASE | re.ASCII)
#: The name of a value that is a key or names a listener.
NAMES = re.compile(r'token|secret|pass(w|c|p|$)|pwd|auth(?!or(?!i[sz]))|jwt|credential|key(?!word)|sig($|[_n])|session|e-?mail|user',
                   re.IGNORECASE | re.ASCII)


def is_private(key, is_at_apple):
    """Returns whether an address, given as its feed_key, can be made for one listener."""
    host, rest = re.fullmatch(r'([^/?#:]*)(?::[0-9]*)?(.*)', key, re.DOTALL).groups()
    text = host.rstrip('.') + urllib.parse.unquote(rest)
    if PAID.match(text) or UNCERTAIN.match(text) or WORDS.search(text) or not is_at_apple and MIXED.match(text):
        return True
    names = (part.partition('=')[0] for part in re.split('[?&;#/]', text) if '=' in part)
    return any(map(NAMES.search, names))


def fingerprint(address, is_at_apple=False):
    """Returns the shortened hash of a feed address as the app compares it, or None where the address proves nothing.

    `tests/feed-addresses.json` has examples for both sides.
    """
    address = (address or '').strip()
    if len(address) > ADDRESS_LIMIT or not PLAIN.fullmatch(address):
        return None
    # Without http or https two addresses are still equally secret, because everybody can try both.
    key = feed_key(address)
    return None if is_private(key, is_at_apple) else hashlib.sha256(key.encode()).digest()[:FINGERPRINT_BYTES]


def public_addresses(database):
    """Returns the content of each file by its two digits.

    All podcasts count, inactive ones as well, with the address from before a move, which a listener can still have.
    A file is a row of entries with ENTRY_BYTES bytes in ascending order.
    """
    files = [set() for _ in range(256)]
    rows = database.execute('SELECT url, nullif(originalUrl, url), CAST(itunesId AS INTEGER) > 0 FROM podcasts')
    for address, former, is_at_apple in rows:
        # Apple lists the present address, so its ID says nothing about the former one.
        for found in (fingerprint(address, is_at_apple), fingerprint(former)):
            if found:
                files[found[0]].add(found[1:])
    return {f'{number:02x}': b''.join(sorted(entries)) for number, entries in enumerate(files)}


def count(entries):
    """Returns how many addresses the files have that an index names."""
    return sum(entry['size'] for entry in entries) // ENTRY_BYTES
