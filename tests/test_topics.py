"""Tests for the topics of podcasts."""
import unittest

from topics import TOPICS, topic_codes


class TopicTests(unittest.TestCase):
    """What the words of the Podcast Index mean."""

    def test_split_categories(self):
        """Several words of one category count once, and a subtopic says more than its topic."""
        self.assertEqual(topic_codes(['Society', 'Culture']), [500])
        self.assertEqual(topic_codes(['Society', 'Culture', 'Personal', 'Journals']), [502])
        self.assertEqual(topic_codes(['Religion', 'Spirituality', 'Christianity']), [1702])

    def test_order(self):
        """The first topic is the main one, also if a further one brings its subtopic first."""
        self.assertEqual(topic_codes(['Business', 'Health', 'Fitness', 'Mental', 'Careers']), [1601, 1403])
        self.assertEqual(topic_codes(['Technology', 'News', 'Daily']), [200, 102])

    def test_merged_topics(self):
        """Government belongs to the news, science and education are one topic."""
        self.assertEqual(topic_codes(['Government']), [101])
        self.assertEqual(topic_codes(['Science', 'Education', 'How to']), [301, 311, 313])

    def test_words_of_several_topics(self):
        """The topic before such a word decides."""
        self.assertEqual(topic_codes(['Music', 'Commentary']), [901])
        self.assertEqual(topic_codes(['News', 'Politics', 'Commentary']), [105, 104])
        self.assertEqual(topic_codes(['Music', 'History', 'Interviews']), [902, 903])
        self.assertEqual(topic_codes(['Fiction', 'Science']), [802])
        self.assertEqual(topic_codes(['History', 'Music']), [400, 900])
        self.assertEqual(topic_codes(['Science', 'Fiction']), [301, 800])

    def test_nothing_is_guessed(self):
        """Unknown words and words without their topic give none."""
        self.assertEqual(topic_codes(['Weather', 'Interviews', '']), [])
        self.assertEqual(topic_codes([]), [])

    def test_spellings(self):
        """Case and hyphens do not matter."""
        self.assertEqual(topic_codes(['ARTS', 'Leisure', 'video-games', 'Non-profit']), [1000, 1208, 1606])

    def test_numbers(self):
        """The 17 topics are numbered in their order, and so are the subtopics of each."""
        self.assertEqual([topic['number'] for topic in TOPICS], list(range(1, 18)))
        for topic in TOPICS:
            numbers = [subtopic['number'] for subtopic in topic['subtopics']]
            self.assertEqual(numbers, list(range(1, len(numbers) + 1)))


if __name__ == '__main__':
    unittest.main()
