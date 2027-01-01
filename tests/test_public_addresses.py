"""Tests for the proof that a feed address is public."""
import hashlib
import json
import pathlib
import sqlite3
import time
import unittest

from public_addresses import fingerprint, public_addresses

#: The tests of the app read the same addresses.
EXAMPLES = json.loads((pathlib.Path(__file__).parent / 'feed-addresses.json').read_text(encoding='utf-8'))


class PublicAddressTests(unittest.TestCase):
    """Which addresses are listed, and how."""

    def collect(self, *rows):
        """Returns the files for rows of an address, the one before it and the ID at Apple."""
        database = sqlite3.connect(':memory:')
        self.addCleanup(database.close)
        database.execute('CREATE TABLE podcasts (url TEXT, originalUrl TEXT, itunesId)')
        database.executemany('INSERT INTO podcasts VALUES (?, ?, ?)', rows)
        return public_addresses(database)

    def test_an_address_counts_as_the_app_compares_it(self):
        """The first 64 bits of the SHA-256 of the address as the app compares it."""
        for address, key in EXAMPLES['public'].items():
            with self.subTest(address=address):
                self.assertEqual(fingerprint(address), hashlib.sha256(key.encode()).digest()[:8])

    def test_what_can_be_a_key_is_no_proof(self):
        """Somebody submitted a private address, or the app writes it in another way."""
        for name in ('rewritten', 'keys', 'closed'):
            for address in EXAMPLES[name]:
                with self.subTest(address=address):
                    self.assertIsNone(fingerprint(address))
        for address in (None, '', 'example.com/feed', 'feed://example.com/feed', 'https://', 'https://example.com/' + 'a' * 5000):
            with self.subTest(address=address):
                self.assertIsNone(fingerprint(address))

    def test_some_services_need_an_id_at_apple(self):
        """Their addresses do not show whether they are for one listener. The ID says nothing about the address before a move."""
        for address in EXAMPLES['publicWithAppleID']:
            with self.subTest(address=address):
                self.assertIsNone(fingerprint(address))
                self.assertIsNotNone(fingerprint(address, is_at_apple=True))
                for at_apple, count in ((0, 0), ('', 0), (None, 0), (123, 1), ('123', 1)):
                    self.assertEqual(sum(map(len, self.collect((address, address + '/old', at_apple)).values())), count * 7)
        for address in EXAMPLES['keys'] + EXAMPLES['closed']:
            with self.subTest(address=address):
                self.assertIsNone(fingerprint(address, is_at_apple=True))

    def test_a_hostile_address_takes_no_time(self):
        """Anybody can submit thousands of them."""
        start = time.perf_counter()
        for part in ('?key', 'key', '?', '&key', '.', '/', '%3Fkey', '%', ';', '/private', 'substack.com/', 'a.'):
            for start_of in ('https://example.com/', 'https://api.substack.com/', 'https://'):
                fingerprint((start_of + part * 4096)[:4096])
        self.assertLess(time.perf_counter() - start, 0.5)

    def test_the_files(self):
        """Each has the rest of its hashes in order and without repetition."""
        numbers = range(2000)
        files = self.collect(*((f'https://example.com/{n}', f'http://example.com/{n + 1000}/', 0) for n in numbers), (None, '', ''))
        self.assertEqual(list(files), [f'{n:02x}' for n in range(256)])
        found = [bytes.fromhex(digits) + data[at:at + 7] for digits, data in files.items() for at in range(0, len(data), 7)]
        self.assertEqual(found, sorted({fingerprint(f'https://example.com/{n}') for n in range(3000)}))


if __name__ == '__main__':
    unittest.main()
