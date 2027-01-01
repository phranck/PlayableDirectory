"""Turns the categories of the Podcast Index into the 17 topics of Playable and their subtopics.

The Podcast Index splits Apple's categories into words and names each word once: "Society & Culture" becomes "Society"
and "Culture", and "Music History" becomes "Music" and "History". `topics.json` lists the words of every topic. A code is
the number of the topic times 100 plus the number of the subtopic, and 0 stands for no subtopic. The app knows the same
numbers, so a number is never given to another topic.
"""
import json
import pathlib

TOPICS = json.loads((pathlib.Path(__file__).parent / 'topics.json').read_text(encoding='utf-8'))
#: Which topic a word names on its own.
_TOPIC_OF_WORD = {word: topic['number'] for topic in TOPICS for word in topic['words']}
#: The code of a word inside of a topic.
_CODES = {(topic['number'], word): topic['number'] * 100 + subtopic['number']
          for topic in TOPICS for subtopic in topic['subtopics'] for word in subtopic['words']}
#: The topics that have a subtopic with this word.
_PARENTS = {}
for _number, _word in _CODES:
    _PARENTS.setdefault(_word, []).append(_number)


def _code(word, seen):
    """Returns the code of a word after the topics in `seen`, or None where nothing tells what it means."""
    parents = _PARENTS.get(word, [])
    own = _TOPIC_OF_WORD.get(word)
    if own:
        # "Music, History" is the history of music. Without a fitting topic right before it, the word is a topic itself.
        topic = seen[-1] if seen and seen[-1] in parents and seen[-1] != own else own
        return _CODES.get((topic, word), topic * 100)
    if len(parents) == 1:
        return _CODES[parents[0], word]
    return next((_CODES[topic, word] for topic in reversed(seen) if topic in parents), None)


def topic_codes(categories):
    """Returns the codes for the categories of a podcast in their order. The first one belongs to its main topic.

    A topic without subtopic is only named where none of its subtopics is. Unknown words and words that fit several
    topics are left out, because nothing is guessed.
    """
    codes, seen = [], []
    for category in categories:
        code = _code(category.lower().replace('-', ' '), seen)
        if code is None:
            continue
        topic = code // 100
        seen.append(topic)
        if code in codes or (code % 100 == 0 and any(known // 100 == topic for known in codes)):
            continue
        if topic * 100 in codes:
            codes[codes.index(topic * 100)] = code
        else:
            codes.append(code)
    return codes
