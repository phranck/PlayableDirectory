"""Tests for what identifies a podcast."""
import unittest

from podcast_rules import language_code, plain_text, podcast_id


class RuleTests(unittest.TestCase):
    """The ID, the language and the plain text of a podcast."""

    def test_language_code(self):
        """Regions, old codes, three letters and names all lead to one code. Everything else counts as undetermined."""
        for text, code in {'de': 'de', 'DE-at': 'de', 'de_CH': 'de', ' en-us, d': 'en', 'den': 'den', 'iw': 'he',
                           'nb-NO': 'no', 'zh-Hant': 'zh', 'cmn-CN': 'zh', 'ger-DE': 'de', 'eng': 'en',
                           'français': 'fr', 'english': 'en', '': 'und', None: 'und', '#': 'und', 'notselec': 'und',
                           'null': 'und', '../x': 'und'}.items():
            with self.subTest(text=text):
                self.assertEqual(language_code(text), code)

    def test_plain_text(self):
        """Tags and entities disappear, also those that were escaped twice."""
        self.assertEqual(plain_text('<p>Kaffee &amp;amp; Kuchen</p>\n&lt;b&gt;live'), 'Kaffee & Kuchen live')
        self.assertEqual(plain_text('&amp;lt;b&amp;gt;x'), 'x')

    def test_derived_id(self):
        """The example of the podcast:guid specification. Every scheme is dropped, such as `feed+https`."""
        for address in ('https://mp3s.nashownotes.com/pc20rss.xml', 'feed+https://mp3s.nashownotes.com/pc20rss.xml/'):
            with self.subTest(address=address):
                self.assertEqual(podcast_id('', address), '917393e3-1b1e-5cef-ace4-edaa54e1f810')

    def test_an_unusable_guid_counts_as_none(self):
        """One that is too long is an accident, as in the app. One with control characters fits into no file."""
        derived = podcast_id('', 'https://example.com/feed')
        for guid, expected in {' ABC\n': 'abc', 'a' * 200: 'a' * 200, 'a' * 201: derived, '🎙' * 101: derived, 'a\tb': derived,
                               'a\u200bb': 'a\u200bb', None: derived}.items():
            with self.subTest(guid=guid):
                self.assertEqual(podcast_id(guid, 'https://example.com/feed'), expected)


if __name__ == '__main__':
    unittest.main()
