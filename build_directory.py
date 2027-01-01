#!/usr/bin/env python3
"""Builds the weekly catalog of each language from the Podcast Index database.

Every active podcast is in exactly one catalog, `<language>.tsv.xz`. A line is a podcast, the most popular first, and
its fields stand between tabs in the order of FIELDS. `index.json` names all catalogs with what the app needs to check
them. `addresses-<digits>.bin` lists all public feed addresses, as public_addresses.py explains. The same database, lists,
bindings and Python always give the same bytes, and everybody can have most of them. So whoever knows the size or the checksum of
a catalog can find out which podcasts are on the private list, by trying. Nothing here tells either, nor an ID.

Everything in the database was written by strangers, so no field is taken over without a limit and a check.
"""
import argparse
import hashlib
import json
import lzma
import pathlib
import re
import sqlite3
import sys
import unicodedata
import urllib.parse
from datetime import datetime, timezone

from podcast_rules import (ACTIVE_SECONDS, BINDINGS, CATEGORY_COLUMNS, MINIMUM_EPISODES, language_code, latest_update, plain_text,
                           podcast_id)
from public_addresses import count, public_addresses
from topics import topic_codes

#: Raised with every change that an older app cannot read.
FORMAT = 2
#: `id` is empty where the app derives the same one from the feed address. `country` is the region of the language.
#: `minutes` is the length of the newest episode, `first` and `newest` are days since 1970.
#: `front` is the place from 1 among the podcasts of the language that are suggested before all others, or empty.
#: `unsuggested` is 1 where the app shows the podcast only to somebody who looks for its name or author.
FIELDS = ['id', 'feed', 'title', 'author', 'text', 'cover', 'country', 'topics', 'minutes', 'episodes', 'first', 'newest',
          'popularity', 'binding', 'explicit', 'front', 'unsuggested']
TITLE_LIMIT = 200
TEXT_LIMIT = 160
ADDRESS_LIMIT = 1000
#: How much of a text is read at all. Removing the markup of a hostile one would take too long.
RAW_LIMIT = 4000
DAY = 24 * 3600
#: A new catalog may have this share more or fewer podcasts than the one before.
TOLERANCE = 0.1
#: Smaller catalogs change more than that from week to week.
SMALLEST_COMPARED = 1000
#: Joins letters in Persian and pictures in emoji. All other invisible characters disappear.
JOINERS = '\u200c\u200d'
#: Letters and signs that look like a space.
BLANKS = dict.fromkeys(map(ord, '\u115f\u1160\u2800\u3164\uffa0'), ' ')
#: More accents and vowel signs than these on one letter are no writing.
MOST_MARKS = 8


class CatalogError(Exception):
    """The new catalogs must not replace the ones before."""


def clean(text, limit):
    """Returns one line without markup and invisible characters, shortened at a word where it is too long."""
    text = unicodedata.normalize('NFC', plain_text((text or '')[:RAW_LIMIT]).translate(BLANKS))
    text = ''.join(c for c in text if c in JOINERS or unicodedata.category(c) not in ('Cc', 'Cf', 'Cs', 'Co'))
    text = ' '.join(without_heaps_of_marks(text).split())
    if len(text) <= limit:
        return text
    start = text[:limit - 1]
    space = start.rfind(' ')
    # Some languages have no spaces, and there the text ends anywhere.
    return start[:space if space > limit // 2 else None].rstrip(' ,;:-' + JOINERS) + '…'


def without_heaps_of_marks(text):
    """Returns the text with at most MOST_MARKS marks in a row."""
    result, marks = [], 0
    for c in text:
        marks = marks + 1 if unicodedata.category(c) in ('Mn', 'Me') else 0
        if marks <= MOST_MARKS:
            result.append(c)
    return ''.join(result)


def is_visible(text):
    """Returns whether a text has a letter, a digit or a sign."""
    return any(unicodedata.category(c)[0] in 'LNPS' for c in text)


def is_host(host):
    """Returns whether the app can read a host. It refuses the whole address otherwise."""
    if not host.isascii():
        # The codec lets through what the rules for international names forbid at the ends of a part, and foreign digits.
        for part in host.split('.'):
            if part[:1] == '-' or part[-1:] == '-' or unicodedata.category(part[:1] or 'a')[0] == 'M' or re.search(r'[^\D0-9]', part):
                return False
        try:
            host = host.encode('idna').decode('ascii')
        except UnicodeError:
            return False
    return re.fullmatch(r'[A-Za-z0-9._-]+', host) is not None


def web_address(text):
    """Returns a plain http or https address, or an empty text for everything else.

    `tests/addresses.json` has examples that the app reads in the same way.
    """
    text = (text or '').strip()
    if len(text) > ADDRESS_LIMIT or not re.fullmatch(r'[^\s\x00-\x20\x7f-\x9f<>"\\]+', text) or not text.isprintable():
        return ''
    try:
        parts = urllib.parse.urlsplit(text)
        is_web = parts.scheme in ('http', 'https') and is_host(parts.hostname or '') and parts.port != 0
    except ValueError:
        return ''
    return text if is_web and '@' not in parts.netloc else ''


def country(language):
    """Returns the region of a language such as `de-AT` in capitals, or an empty text without one."""
    found = re.fullmatch(r'[a-z]{2,3}(?:[-_][a-z]{4})?[-_]([a-z]{2})', (language or '').strip().lower())
    return found.group(1).upper() if found else ''


def number(value, most):
    """Returns a whole number between 0 and `most`, and 0 for everything that is none."""
    return min(max(value, 0), most) if isinstance(value, int) else 0


def read_bindings(paths):
    """Returns the number of the binding for each podcast ID from files with `{"<ID>": {"binding": <number>}}`."""
    bindings = {}
    for path in paths:
        for key, result in json.loads(path.read_text(encoding='utf-8')).items():
            if result['binding'] not in BINDINGS:
                raise ValueError(f'{path}: {key} has no valid binding')
            bindings[key] = result['binding']
    return bindings


def read_unsuggested(path):
    """Returns the podcast IDs of a private list, which has one in each line.

    Raises CatalogError where a line has something else or no line has one. Nothing from the list gets into the message, because
    messages end up in logs.
    """
    lines = [line.strip().lower() for line in path.read_text(encoding='utf-8', errors='replace').splitlines() if line.strip()]
    wrong = sum(not re.fullmatch(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}', line) for line in lines)
    if wrong or not lines:
        raise CatalogError(f"The list of podcasts that are not suggested has {f'{wrong} lines without an ID' if wrong else 'no ID'}")
    return set(lines)


def front_places(front):
    """Returns the place from 1 by language and podcast ID."""
    return {(language, entry['id']): place for language, entries in front.items() for place, entry in enumerate(entries, 1)}


def tell_marks(places, unsuggested, front):
    """Warns about each podcast of the front list that has no place, and tells how many of the other list were found.

    `places` has the language and the place of every podcast that got one, `unsuggested` is the number or None without a list.
    """
    for language, entries in front.items():
        for place, entry in enumerate(entries, 1):
            if (language, place) not in places:
                print(f"Warning: {language} lacks {entry['title']}, which front.json names")
    if unsuggested is not None:
        print(f'{unsuggested} podcasts are marked as not suggested')


def podcasts(database, bindings, front=None, unsuggested=frozenset()):
    """Yields the language and the fields of every active podcast, the most popular first.

    `front` has the podcasts of `front.json`, `unsuggested` the IDs of those that are not suggested.

    One without a usable feed address or name is left out, and so is a feed that is already there with another ID.
    """
    now = latest_update(database) or 0
    rows = database.execute(
        f'''SELECT podcastGuid, url, title, itunesAuthor, description, imageUrl, language, newestEnclosureDuration, episodeCount,
                   oldestItemPubdate, newestItemPubdate, popularityScore, explicit, {', '.join(CATEGORY_COLUMNS)}
            FROM podcasts
            WHERE dead = 0 AND episodeCount >= :episodes AND newestItemPubdate > :since
            ORDER BY popularityScore DESC, min(newestItemPubdate, :now) DESC, id''',
        {'episodes': MINIMUM_EPISODES, 'now': now, 'since': now - ACTIVE_SECONDS})
    places, seen = front_places(front or {}), set()
    for guid, url, title, author, text, cover, language, seconds, episodes, first, newest, popularity, explicit, *categories in rows:
        feed, title = web_address(url), clean(title, TITLE_LIMIT)
        if not feed or not is_visible(title):
            continue
        key, derived = podcast_id(guid, feed), podcast_id('', feed)
        # The derived ID is the same with http and https, so it also tells whether the feed was there.
        if key in seen or derived in seen:
            continue
        seen |= {key, derived}
        newest, language, region = number(newest, now), language_code(language), country(language)
        yield language, [
            '' if key == derived else key, feed, title, clean(author, TITLE_LIMIT), clean(text, TEXT_LIMIT), web_address(cover),
            region, ' '.join(map(str, topic_codes([c for c in categories if c]))), (number(seconds, DAY) + 30) // 60,
            number(episodes, 99999), number(first, newest) // DAY, newest // DAY, number(popularity, 99999), bindings.get(key, ''),
            1 if explicit == 1 else '', places.get((language, key), ''), 1 if key in unsuggested else '']


def check(index, catalogs, previous, examples, minimums):
    """Raises CatalogError where the new catalogs are too small, differ too much from the ones before or lack most of the well-known podcasts."""
    counts = {entry['language']: entry['count'] for entry in index['catalogs']}
    total = sum(counts.values())
    problems = [] if total else ['There is no active podcast']
    if total < minimums.get('total', 0):
        problems.append(f"{total} podcasts in all, at least {minimums['total']} are expected")
    problems += [f'{language} has {counts.get(language, 0)} podcasts, at least {least} are expected'
                 for language, least in minimums.get('languages', {}).items() if counts.get(language, 0) < least]
    for entry in (previous or {}).get('catalogs', []):
        before, after = entry['count'], counts.get(entry['language'], 0)
        if max(before, after) >= SMALLEST_COMPARED and abs(after - before) > before * TOLERANCE:
            problems.append(f"{entry['language']} had {before} podcasts and now has {after}")
    listed, listed_before = (count((each or {}).get('addresses', [])) for each in (index, previous))
    if listed < minimums.get('addresses', 0):
        problems.append(f"{listed} public addresses, at least {minimums['addresses']} are expected")
    if listed_before >= SMALLEST_COMPARED and abs(listed - listed_before) > listed_before * TOLERANCE:
        problems.append(f'{listed_before} public addresses before and now {listed}')
    for language, addresses in examples.items():
        known = {line.split('\t')[1] for line in catalogs.get(language, [])}
        absent = [address for address in addresses if address not in known]
        # A single one can have ended or moved.
        if len(absent) * 2 > len(addresses):
            problems.append(f"{language} lacks {', '.join(absent)}")
        elif absent:
            print(f"Warning: {language} lacks {', '.join(absent)}, which examples.json names")
    if problems:
        raise CatalogError('; '.join(problems))


def build(database, folder, bindings, previous=None, examples=None, minimums=None, front=None, unsuggested=frozenset()):
    """Writes the catalogs and their index into an empty folder and returns the index.

    Raises CatalogError before anything is written where `check` finds something wrong.
    """
    catalogs, places, marked = {}, set(), 0
    for language, fields in podcasts(database, bindings, front, unsuggested):
        catalogs.setdefault(language, []).append('\t'.join(map(str, fields)))
        *_, place, is_unsuggested = fields
        places.add((language, place))
        marked += is_unsuggested == 1
    now = latest_update(database)
    order = sorted(catalogs, key=lambda language: (-len(catalogs[language]), language))
    index = {'format': FORMAT, 'date': datetime.fromtimestamp(now or 0, timezone.utc).date().isoformat(),
             'catalogs': [{'language': language, 'count': len(catalogs[language])} for language in order]}
    addresses = public_addresses(database)
    index['addresses'] = [{'digits': digits, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                          for digits, data in addresses.items()]
    check(index, catalogs, previous, examples or {}, minimums or {})
    tell_marks(places, marked if unsuggested else None, front or {})
    for entry in index['catalogs']:
        lines = '\n'.join(catalogs.pop(entry['language'])) + '\n'
        data = lines.encode()
        packed = lzma.compress(data, preset=6)
        (folder / f"{entry['language']}.tsv.xz").write_bytes(packed)
        entry.update(unpacked=len(data), size=len(packed), sha256=hashlib.sha256(packed).hexdigest())
    for digits, data in addresses.items():
        (folder / f'addresses-{digits}.bin').write_bytes(data)
    # The index comes last, so it never names a catalog that is not there yet.
    (folder / 'index.json').write_text(json.dumps(index, indent=1) + '\n', encoding='utf-8')
    return index


def main():
    """Builds all catalogs from an unpacked database."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('database', type=pathlib.Path, help='unpacked SQLite file of the Podcast Index')
    parser.add_argument('folder', type=pathlib.Path, help='new or empty folder for the catalogs')
    parser.add_argument('--bindings', type=pathlib.Path, nargs='*', default=[], help='JSON objects with the number of the book binding per podcast ID')
    parser.add_argument('--previous', type=pathlib.Path, help='index.json of the catalogs in use')
    parser.add_argument('--examples', type=pathlib.Path, help='JSON object with feed addresses per language, of which half must be there')
    parser.add_argument('--minimums', type=pathlib.Path, help='JSON object with the least number of podcasts in `total` and per language in `languages`, and of public feed addresses in `addresses`')
    parser.add_argument('--front', type=pathlib.Path, help='JSON object with the podcasts per language that are suggested first, in their order')
    parser.add_argument('--unsuggested', type=pathlib.Path, help='private list with the ID of a podcast in each line that is not suggested')
    options = parser.parse_args()
    options.folder.mkdir(parents=True, exist_ok=True)
    if any(options.folder.iterdir()):
        parser.error(f'{options.folder} is not empty')
    previous, examples, minimums, front = (path and json.loads(path.read_text(encoding='utf-8'))
                                           for path in (options.previous, options.examples, options.minimums, options.front))
    # `immutable` keeps SQLite from writing anything beside the database.
    database = sqlite3.connect(f'{options.database.resolve(strict=True).as_uri()}?mode=ro&immutable=1', uri=True)
    database.text_factory = lambda data: data.decode('utf-8', 'replace')
    try:
        unsuggested = read_unsuggested(options.unsuggested) if options.unsuggested else frozenset()
        index = build(database, options.folder, read_bindings(options.bindings), previous, examples, minimums, front, unsuggested)
    except CatalogError as error:
        sys.exit(f'The catalogs before stay in use: {error}')
    finally:
        database.close()
    for entry in index['catalogs']:
        print(f"{entry['language']:4} {entry['count']:8} podcasts {entry['size']:10} bytes")
    print(f"{count(index['addresses'])} public addresses {sum(e['size'] for e in index['addresses'])} bytes")
    print(f"{len(index['catalogs'])} catalogs, {sum(e['count'] for e in index['catalogs'])} podcasts, "
          f"{sum(e['size'] for e in index['catalogs'])} bytes")


if __name__ == '__main__':
    main()
