"""Pinyin hints for a single prediction menu, shared with offline replay."""

import re

from pypinyin import lazy_pinyin


def spelling(word):
    if not re.fullmatch(r'[\u3400-\u9fff]{2,}', word):
        return ''
    py = ''.join(lazy_pinyin(word))
    return py if re.fullmatch('[a-z]{4,}', py) else ''
