"""Local matching only. Never expose the preceding lines to the model."""
from functools import lru_cache
import random
import re

from platforms import capabilities, native
from . import emoji_library


def _bigrams(text):
    return {word[i:i+2] for word in re.findall(r'[\u3400-\u9fff\uf900-\ufaff]+', text)
            for i in range(len(word)-1)}


@lru_cache(maxsize=2)
def _index(path, stamp):
    data = emoji_library._load(path)
    if (type(data) is not dict or set(data) != {'v','items'} or type(data['v']) is not int
            or data['v'] != 1 or type(data['items']) is not list or len(data['items']) > 6000):
        return ()
    entries = []
    for row in data['items']:
        if (type(row) is not dict or set(row) != {'q','a'} or not all(
                type(row[k]) is str and row[k].strip() and len(row[k]) <= limit and row[k].isprintable()
                for k,limit in (('q',80),('a',40)))):
            return ()
        entries.append((_bigrams(row['q']), row['a']))
    return entries


def select(home, room, now, incoming):
    if home is None:
        return []
    path = home/'exemplars.json'
    try:
        # Recheck privacy on permission, link or directory changes, too.
        if capabilities.windows_host():
            with native.directory(home) as pinned:
                if not native.private_directory(home, handle=pinned):
                    return []
                native.private_stat(pinned, path.name)
        s = path.lstat()
        parent = home.lstat()
        entries = _index(path, (s.st_mtime_ns, s.st_ctime_ns, s.st_size, s.st_mode, s.st_nlink, s.st_ino, parent.st_mode, parent.st_uid))
    except (OSError, ValueError, RecursionError):
        return []
    query = _bigrams(incoming)
    scores, short = {}, {}
    for words, answer in entries:
        count = len(query & words)
        if count >= 2:
            scores[answer] = max(count, scores.get(answer, 0))
        if len(answer) <= 8:
            short[answer] = None
    picked = sorted(scores, key=scores.get, reverse=True)[:5]
    for answer in picked:
        short.pop(answer, None)
    rng = random.Random(f'{room}:{now//60}')
    return picked + rng.sample(list(short), min(8-len(picked), len(short)))
