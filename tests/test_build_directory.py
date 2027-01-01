"""Tests for the weekly catalogs, on a small invented database in memory."""
import contextlib
import hashlib
import io
import json
import lzma
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest
import unittest.mock

import build_directory
import public_addresses
from build_directory import FIELDS, CatalogError, clean, web_address
from podcast_rules import podcast_id

HERE = pathlib.Path(__file__).parent
SAMPLE = (HERE / 'sample.sql').read_text(encoding='utf-8')
#: The tests of the app read the same addresses.
ADDRESSES = HERE / 'addresses.json'
#: The podcasts that are suggested first.
FRONT = HERE.parent / 'front.json'
NOW = 1_800_000_000


class DirectoryTests(unittest.TestCase):
    """What is in the catalogs, and when they are not written."""

    def setUp(self):
        """Opens the sample and makes a folder for the results."""
        self.database = sqlite3.connect(':memory:')
        self.addCleanup(self.database.close)
        self.database.executescript(SAMPLE)
        # The newest update in the sample was an hour ago.
        clock = unittest.mock.patch('time.time', return_value=NOW + 3600.0)
        clock.start()
        self.addCleanup(clock.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = pathlib.Path(folder.name)

    def add(self, **columns):
        """Adds an active German podcast with these columns."""
        row = {'podcastGuid': '', 'url': 'https://example.com/new', 'title': 'New', 'language': 'de', 'dead': 0, 'episodeCount': 3,
               'newestItemPubdate': NOW, 'oldestItemPubdate': 0, 'lastUpdate': NOW, 'popularityScore': 99, **columns}
        self.database.execute(f"INSERT INTO podcasts ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))

    def build(self, bindings=None, **options):
        """Builds the catalogs and returns the podcasts of each language as dictionaries."""
        self.index = build_directory.build(self.database, self.folder, bindings or {}, **options)
        return {entry['language']: self.read(entry['language']) for entry in self.index['catalogs']}

    def read(self, language):
        """Returns the podcasts in the file of a language."""
        text = lzma.decompress((self.folder / f'{language}.tsv.xz').read_bytes()).decode()
        self.assertTrue(text.endswith('\n'))
        return [dict(zip(FIELDS, line.split('\t'), strict=True)) for line in text[:-1].split('\n')]

    def test_every_language_has_its_podcasts_by_popularity(self):
        """Regions and names of a language lead to one catalog. Ended and repeated podcasts are in none."""
        titles = {language: [p['title'] for p in podcasts] for language, podcasts in self.build().items()}
        self.assertEqual(titles, {'de': ['Kaffeeküche Köln', 'Bergfunk', 'Velo Geschichten'],
                                  'en': ['Night Notes', 'Tea and Orbits'], 'ja': ['東京ラジオ散歩']})

    def test_the_fields_of_a_podcast(self):
        """All that the app shows and sorts by."""
        key = '0b1e6c1a-0000-4000-8000-000000000001'
        self.assertEqual(self.build({key: 27})['de'][0], {
            'id': key, 'feed': 'https://feeds.example.com/kaffeekueche', 'title': 'Kaffeeküche Köln', 'author': 'Mara Muster',
            'text': 'Zwei Leute reden & trinken Kaffee .', 'cover': 'https://img.example.com/kaffee.jpg', 'country': 'DE',
            'topics': '500 1206', 'minutes': '38', 'episodes': '120', 'first': '17361', 'newest': '20832', 'popularity': '9',
            'binding': '27', 'explicit': '', 'front': '', 'unsuggested': ''})

    def test_what_is_absent_stays_empty(self):
        """An ID that follows from the address is left out, and a podcast without a binding has none."""
        podcast = self.build()['de'][1]
        self.assertEqual((podcast['id'], podcast['binding'], podcast['country']), ('', '', 'AT'))
        self.assertEqual(self.read('en')[0]['explicit'], '1')

    def test_a_guid_equal_to_the_derived_one_is_left_out(self):
        """Many feeds write down the ID that follows from their address."""
        self.add(podcastGuid=podcast_id('', 'https://example.com/new').upper())
        self.assertEqual(self.build()['de'][0]['id'], '')

    def test_only_active_podcasts(self):
        """One with two episodes, an ended one and one that was silent for a year are in no catalog."""
        for title, columns in {'short': {'episodeCount': 2}, 'dead': {'dead': 1}, 'silent': {'newestItemPubdate': NOW - 366 * 86400},
                               'active': {'newestItemPubdate': NOW - 364 * 86400}}.items():
            self.add(title=title, url=f'https://example.com/{title}', **columns)
        self.assertEqual([p['title'] for p in self.build()['de']], ['active', 'Kaffeeküche Köln', 'Bergfunk', 'Velo Geschichten'])

    def test_the_index_describes_the_files(self):
        """The app checks a file by its size and its checksum."""
        self.build()
        self.assertEqual(json.loads((self.folder / 'index.json').read_text()), self.index)
        self.assertEqual((self.index['format'], self.index['date']), (2, '2027-01-15'))
        self.assertEqual({path.name for path in self.folder.iterdir()}, {'index.json', 'de.tsv.xz', 'en.tsv.xz', 'ja.tsv.xz', *(f'addresses-{n:02x}.bin' for n in range(256))})
        for entry in self.index['catalogs']:
            data = (self.folder / f"{entry['language']}.tsv.xz").read_bytes()
            self.assertEqual((entry['size'], entry['sha256']), (len(data), hashlib.sha256(data).hexdigest()))
            self.assertEqual(entry['unpacked'], len(lzma.decompress(data)))
            self.assertEqual(entry['count'], len(self.read(entry['language'])))

    def test_the_index_describes_the_public_addresses(self):
        """All addresses are there, of inactive podcasts and from before a move as well."""
        self.build()
        entries = self.index['addresses']
        self.assertEqual([entry['digits'] for entry in entries], [f'{n:02x}' for n in range(256)])
        files = {entry['digits']: (self.folder / f"addresses-{entry['digits']}.bin").read_bytes() for entry in entries}
        for entry in entries:
            data = files[entry['digits']]
            self.assertEqual((entry['size'], entry['sha256']), (len(data), hashlib.sha256(data).hexdigest()))
        self.assertEqual(files, public_addresses.public_addresses(self.database))
        self.assertEqual(sum(map(len, files.values())), 9 * 7)

    def test_too_few_addresses_replace_nothing(self):
        """Without its address a feed would wait for its owner again."""
        self.build(minimums={'addresses': 9})
        with self.assertRaisesRegex(CatalogError, '9 public addresses, at least 10'):
            self.build(minimums={'addresses': 10})
        with self.assertRaisesRegex(CatalogError, '2000 public addresses before and now 9'):
            self.build(previous={'addresses': [{'digits': '00', 'size': 7000}, {'digits': '01', 'size': 7000}]})
        self.build(previous={'catalogs': []})

    def test_the_same_input_gives_the_same_bytes(self):
        """Otherwise every device would load a catalog again that has not changed."""
        self.build()
        first = {path.name: path.read_bytes() for path in self.folder.iterdir()}
        self.build()
        self.assertEqual({path.name: path.read_bytes() for path in self.folder.iterdir()}, first)

    def test_hostile_fields_stay_in_their_place(self):
        """Neither tabs nor line breaks nor wrong types get into the file."""
        self.add(podcastGuid='a\tb', title='A\tB\nC\x00D\u202eE\u2028F', itunesAuthor='x\x85y', description=None, imageUrl='javascript:alert(1)',
                 language='de-<b>', episodeCount=10 ** 12, popularityScore=10 ** 12, newestEnclosureDuration='long', oldestItemPubdate=-5,
                 newestItemPubdate=NOW * 5, explicit='yes', category1='\t', category2=None)
        podcast = self.build()['de'][0]
        self.assertEqual(podcast, {
            'id': '', 'feed': 'https://example.com/new', 'title': 'A B CDE F', 'author': 'x y', 'text': '', 'cover': '', 'country': '',
            'topics': '', 'minutes': '0', 'episodes': '99999', 'first': '0', 'newest': str(NOW // 86400), 'popularity': '99999',
            'binding': '', 'explicit': '', 'front': '', 'unsuggested': ''})

    def test_a_podcast_without_a_usable_address_or_name_is_left_out(self):
        """Nobody could subscribe to it or recognize it."""
        self.add(url='ftp://example.com/a', title='file')
        self.add(url='https://example.com/b', title='<b></b>\u200b')
        self.assertEqual(self.build()['de'][0]['title'], 'Kaffeeküche Köln')

    def test_a_catalog_that_shrinks_too_much_replaces_nothing(self):
        """A broken database must not empty the catalogs. Small ones may change more."""
        def previous(language, count):
            return {'catalogs': [{'language': language, 'count': count}]}
        with self.assertRaisesRegex(CatalogError, 'de had 1000 podcasts and now has 3'):
            self.build(previous=previous('de', 1000))
        with self.assertRaisesRegex(CatalogError, 'fr had 5000 podcasts and now has 0'):
            self.build(previous=previous('fr', 5000))
        self.assertEqual(list(self.folder.iterdir()), [])
        self.build(previous=previous('de', 999))

    def test_a_date_in_the_future_changes_nothing(self):
        """One wrong clock must neither end all podcasts nor lift its own one to the top."""
        expected = self.build()
        self.database.execute("UPDATE podcasts SET lastUpdate = ? WHERE title = 'Bergfunk'", (NOW * 2,))
        self.assertEqual(self.build(), expected)
        self.assertEqual(self.index['date'], '2027-01-15')
        self.add(title='far', url='https://example.com/far', newestItemPubdate=NOW * 2)
        self.add(title='now', url='https://example.com/now', podcastGuid='now')
        self.assertEqual([p['title'] for p in self.build()['de'][:2]], ['far', 'now'])
        self.add(title='farther', url='https://example.com/farther', newestItemPubdate=NOW * 3)
        self.assertEqual([p['title'] for p in self.build()['de'][:3]], ['far', 'now', 'farther'])

    def test_an_empty_result_replaces_nothing(self):
        """Whatever the reason is, there are always active podcasts."""
        self.database.execute('UPDATE podcasts SET dead = 1')
        with self.assertRaisesRegex(CatalogError, 'no active podcast'):
            self.build()
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_too_few_podcasts_replace_nothing(self):
        """The least numbers hold without the index of the week before."""
        self.build(minimums={'total': 6, 'languages': {'de': 3}})
        for minimums, problem in (({'total': 7, 'languages': {}}, '6 podcasts in all, at least 7'),
                                  ({'total': 0, 'languages': {'de': 4}}, 'de has 3 podcasts, at least 4'),
                                  ({'total': 0, 'languages': {'fr': 1}}, 'fr has 0 podcasts, at least 1')):
            with self.subTest(problem=problem), self.assertRaisesRegex(CatalogError, problem):
                self.build(minimums=minimums)

    def test_the_same_feed_is_there_once(self):
        """With http and https it can have two GUIDs. The more popular entry stays."""
        self.add(title='first', url='https://example.com/feed', podcastGuid='one')
        self.add(title='second', url='http://example.com/feed/', podcastGuid='two', popularityScore=98)
        self.assertEqual([p['title'] for p in self.build()['de'][:2]], ['first', 'Kaffeeküche Köln'])

    def test_a_title_needs_something_to_see(self):
        """Fillers, blanks and joiners alone are no name."""
        for number, title in enumerate(('\u3164', '\u115f\u1160', '\u2800\u2800', '\u200d', '\u0301', '\ufe0f')):
            self.add(url=f'https://example.com/{number}', title=title)
        self.assertEqual(self.build()['de'][0]['title'], 'Kaffeeküche Köln')
        for number, title in enumerate(('7', '🎙', '?!', '東')):
            self.add(url=f'https://example.com/seen{number}', title=title)
        self.assertEqual([p['title'] for p in self.build()['de'][:4]], ['7', '🎙', '?!', '東'])

    def test_ten_percent_are_allowed(self):
        """The limit itself still counts as usual."""
        catalogs = {'catalogs': [{'language': 'de', 'count': 1100}]}
        build_directory.check(catalogs, {}, {'catalogs': [{'language': 'de', 'count': 1000}]}, {}, {})
        with self.assertRaises(CatalogError):
            build_directory.check(catalogs, {}, {'catalogs': [{'language': 'de', 'count': 999}]}, {}, {})

    def test_well_known_podcasts_have_to_be_there(self):
        """They show that the database is complete."""
        self.build(examples={'de': ['https://feeds.example.com/velo']})
        with self.assertRaisesRegex(CatalogError, 'de lacks https://example.com/gone'):
            self.build(examples={'de': ['https://example.com/gone']})

    def test_a_single_well_known_podcast_may_end(self):
        """It is told, and the other catalogs still get their update."""
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.build(examples={'de': ['https://feeds.example.com/velo', 'https://example.com/gone']})
        self.assertIn('de lacks https://example.com/gone,', output.getvalue())

    def test_the_front_list_gives_places_and_moves_nothing(self):
        """The app shows those podcasts first where nobody typed anything. A search still needs the order by popularity."""
        self.add(title='First', podcastGuid='First-ID', url='https://example.com/first', popularityScore=0)
        derived = podcast_id('', 'https://feeds.example.com/bergfunk/')
        before = [p['title'] for p in self.build()['de']]
        podcasts = self.build(front={'de': [{'id': 'first-id', 'title': 'First'}, {'id': derived, 'title': 'Bergfunk'}]})['de']
        self.assertEqual([p['title'] for p in podcasts], before)
        self.assertEqual({p['title']: p['front'] for p in podcasts if p['front']}, {'First': '1', 'Bergfunk': '2'})

    def test_a_podcast_missing_from_the_front_list_is_told(self):
        """It can have ended. The others keep their places, and a podcast has one only in its own language."""
        front = {'de': [{'id': 'gone', 'title': 'Gone'}, {'id': '0b1e6c1a-0000-4000-8000-000000000001', 'title': 'Kaffeeküche Köln'}],
                 'en': [{'id': '0b1e6c1a-0000-4000-8000-000000000001', 'title': 'Elsewhere'}]}
        with contextlib.redirect_stdout(io.StringIO()) as output:
            podcasts = self.build(front=front)
        self.assertEqual(output.getvalue().splitlines(), ['Warning: de lacks Gone, which front.json names',
                                                          'Warning: en lacks Elsewhere, which front.json names'])
        self.assertEqual([p['front'] for p in podcasts['de']], ['2', '', ''])
        self.assertEqual({p['front'] for p in podcasts['en']}, {''})

    def test_what_is_not_suggested_is_marked_in_silence(self):
        """The list is private. Even the number of its podcasts that were found would tell which of them ended this week."""
        derived = podcast_id('', 'https://feeds.example.com/bergfunk/')
        with contextlib.redirect_stdout(io.StringIO()) as output:
            podcasts = self.build(unsuggested={derived, 'secret-id'})
        self.assertEqual([p['title'] for p in podcasts['de'] if p['unsuggested'] == '1'], ['Bergfunk'])
        self.assertEqual(output.getvalue(), '')

    def test_a_list_that_marks_nothing_replaces_nothing(self):
        """Then it is the wrong one, and the app would suggest what it must not."""
        with self.assertRaises(CatalogError) as caught:
            self.build(unsuggested={'secret-id'})
        self.assertEqual(str(caught.exception), 'None of the podcasts that are not suggested is there')
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_the_list_of_what_is_not_suggested(self):
        """One ID in each line, however the lines end."""
        path = self.folder / 'list'
        path.write_bytes(b'\n 0B1E6C1A-0000-4000-8000-000000000001 \r\n\r\n0b1e6c1a-0000-4000-8000-000000000002')
        self.assertEqual(build_directory.read_unsuggested(path), {f'0b1e6c1a-0000-4000-8000-00000000000{n}' for n in (1, 2)})

    def test_a_wrong_list_of_what_is_not_suggested_tells_nothing_of_itself(self):
        """Without the list nothing is published, and the message has only numbers."""
        path = self.folder / 'list'
        for content, problem in ((b' \n', 'has no ID'), (b'0b1e6c1a-0000-4000-8000-000000000001\nsecret\xff\nother', 'has 2 lines without an ID')):
            path.write_bytes(content)
            with self.subTest(problem=problem), self.assertRaises(CatalogError) as caught:
                build_directory.read_unsuggested(path)
            self.assertEqual(str(caught.exception), f'The list of podcasts that are not suggested {problem}')
            self.assertIsNone(caught.exception.__context__)

    def test_the_front_list_of_the_repository(self):
        """Every podcast is there once, with an ID as the catalogs have it and a name for the warning."""
        front = json.loads(FRONT.read_text(encoding='utf-8'))
        entries = [entry for podcasts in front.values() for entry in podcasts]
        self.assertTrue(entries)
        self.assertEqual(len({entry['id'] for entry in entries}), len(entries))
        for entry in entries:
            with self.subTest(title=entry['title']):
                self.assertEqual(podcast_id(entry['id'], entry['feed']), entry['id'])
                self.assertTrue(entry['title'])

    def test_bindings_outside_of_the_collection_are_refused(self):
        """Their numbers run from 1 to 42, and some between them belonged to bindings that are gone."""
        path = self.folder / 'bindings.json'
        path.write_text('{"a": {"binding": 42, "subjects": []}}')
        self.assertEqual(build_directory.read_bindings([path]), {'a': 42})
        for number in (0, 17, 43):
            path.write_text(f'{{"a": {{"binding": {number}, "subjects": []}}}}')
            with self.subTest(number=number), self.assertRaises(CatalogError) as caught:
                build_directory.read_bindings([path])
            # An ID in a log that hides secrets would show whether it is on the private list.
            self.assertEqual(str(caught.exception), 'bindings.json has 1 podcasts without a valid binding')

    def test_the_command(self):
        """It reads a file without changing it and refuses a folder with something in it."""
        source, folder = self.folder / 'feeds.db', self.folder / 'out'
        with contextlib.closing(sqlite3.connect(source)) as copy:
            self.database.backup(copy)
        before = source.read_bytes()
        output = io.StringIO()
        front, unsuggested = self.folder / 'front.json', self.folder / 'list'
        front.write_text(json.dumps({'de': [{'id': '0b1e6c1a-0000-4000-8000-000000000001', 'title': 'Kaffeeküche Köln'}]}))
        unsuggested.write_text('secret')
        arguments = ['build', str(source), str(folder), '--front', str(front), '--unsuggested', str(unsuggested)]
        with unittest.mock.patch.object(sys, 'argv', arguments):
            with self.assertRaisesRegex(SystemExit, 'has 1 lines without an ID$'):
                build_directory.main()
            self.assertEqual(list(folder.iterdir()), [])
            unsuggested.write_text(podcast_id('', 'https://feeds.example.com/bergfunk/'))
            with contextlib.redirect_stdout(output):
                build_directory.main()
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build_directory.main()
        # The size of a catalog is enough to find the private list by trying, so only numbers are told that do not depend on it.
        self.assertEqual(output.getvalue().splitlines(), ['de          3 podcasts', 'en          2 podcasts', 'ja          1 podcasts',
                                                          '9 public addresses', '3 catalogs, 6 podcasts'])
        text = lzma.decompress((folder / 'de.tsv.xz').read_bytes()).decode()
        self.assertEqual([line.split('\t')[-2:] for line in text.splitlines()], [['1', ''], ['', '1'], ['', '']])
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual({path.name for path in self.folder.iterdir()}, {'feeds.db', 'front.json', 'list', 'out'})


class TextTests(unittest.TestCase):
    """How a single text or address is checked."""

    def test_a_long_text_ends_at_a_word(self):
        """Never longer than the limit, and marked as shortened."""
        self.assertEqual(clean('one two three, four', 16), 'one two three…')
        self.assertEqual(clean('東' * 50, 10), '東' * 9 + '…')
        self.assertEqual(clean('one two', 7), 'one two')

    def test_joined_letters_stay(self):
        """Persian and emoji need their joiners."""
        self.assertEqual(clean('می\u200cخواهم 👩\u200d🚀', 50), 'می\u200cخواهم 👩\u200d🚀')

    def test_a_letter_carries_only_some_marks(self):
        """Hundreds of them would cover the lines around it. Real scripts need a few."""
        self.assertEqual(clean('x' + '\u0301' * 150 + 'y', 160), 'x' + '\u0301' * build_directory.MOST_MARKS + 'y')
        self.assertEqual(clean('บ้าน नमस्ते', 50), 'บ้าน नमस्ते')

    def test_markup_does_not_come_back(self):
        """Neither from entities that were escaped twice."""
        self.assertEqual(clean('&amp;lt;b&amp;gt;x &lt;i&gt;y a &amp;lt; b', 50), 'x y a < b')

    def test_a_huge_text_takes_no_time(self):
        """Every bracket could begin a tag."""
        start = time.perf_counter()
        clean('<' * 5_000_000, 160)
        self.assertLess(time.perf_counter() - start, 1)

    def test_the_app_can_read_every_address(self):
        """What the app refuses must not get into a catalog."""
        addresses = json.loads(ADDRESSES.read_text(encoding='utf-8'))
        for text in addresses['accepted']:
            with self.subTest(text=text):
                self.assertEqual(web_address(text), text)
        for text in addresses['refused']:
            with self.subTest(text=text):
                self.assertEqual(web_address(text), '')

    def test_addresses(self):
        """Only plain web addresses are taken over."""
        for text in ('https://example.com/a?b=c', 'https://example.com./a'):
            with self.subTest(text=text):
                self.assertEqual(web_address(f' {text}\n'), text)
        for text in (None, '', 'example.com', '//example.com', 'file:///etc/passwd', 'data:text/html,x', 'javascript:alert(1)', 'https://',
                     'https://user:word@example.com', 'https://a b', 'https://a%20b.com', 'https://[2001:db8::1]/', 'https://a/\tb', 'https://[::1', 'https://a:99999/',
                     'https://a/\u202eb', 'https://a/<b>', 'feed://example.com', 'https://example.com/' + 'a' * 1000):
            with self.subTest(text=text):
                self.assertEqual(web_address(text), '')

    def test_country(self):
        """Only a region of two letters is a country."""
        for text, country in {'de-AT': 'AT', 'de_ch': 'CH', 'zh-Hant-TW': 'TW', 'de': '', 'es-419': '', 'zh-hans': '', None: '',
                              'at': '', 'de-\u0131\u0131': ''}.items():
            with self.subTest(text=text):
                self.assertEqual(build_directory.country(text), country)


if __name__ == '__main__':
    unittest.main()
