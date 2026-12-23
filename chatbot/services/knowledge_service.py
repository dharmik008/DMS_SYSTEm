"""
Knowledge-base search and answering.

Articles are managed by admins (Admin → Knowledge Base). Only ACTIVE articles are used.
Matching is done in memory (fast for a few hundred articles, and works for Hindi/Hinglish too).
"""
from __future__ import annotations

import math
import threading
import time
from typing import Callable

import regex

from ..utils.jscompat import js_len
from . import ai_service
from .extractor import norm

STOPWORDS = frozenset(
    'a an the is are was were be been do does did can could will would should i me my you your we our us it its '
    'of to in on at for from with and or but if what how why when where who which this that these those there here '
    'please tell about kya hai hain ka ki ke ko se mein me main aap aapka aapki kaise kab kahan kaun kyu kyun ho '
    'hota hoti mujhe batao bataiye karte karta karna sakta sakte koi'.split()
)
CACHE_SECONDS = 60
STRONG_MATCH_SCORE = 2.5

_SEPARATORS = regex.compile(r'[^\p{L}\p{N}]+')

# Shared by every service instance, like the module-level cache of the original.
_cache_lock = threading.Lock()
_cache: dict = {'at': 0.0, 'articles': []}


def tokens(text: object) -> list[str]:
    return [w for w in _SEPARATORS.split(norm(text)) if w and js_len(w) > 1 and w not in STOPWORDS]


def clear_cache() -> None:
    with _cache_lock:
        _cache['at'] = 0.0
        _cache['articles'] = []


def _token_set(values) -> set[str]:
    found: set[str] = set()
    for value in values or []:
        found.update(tokens(value))
    return found


def score(article: dict, query_tokens: list[str]) -> float:
    if not query_tokens:
        return 0
    keywords = _token_set(article.get('keywords'))
    questions = _token_set(article.get('questions'))
    title = set(tokens(article.get('title')))
    body = set(tokens(article.get('answer')))
    total = 0.0
    for token in query_tokens:
        if token in keywords:
            total += 3
        if token in questions:
            total += 2
        if token in title:
            total += 2
        if token in body:
            total += 0.5
    return total / math.sqrt(len(query_tokens))


def default_loader() -> list[dict]:
    from ..models import knowledge_article
    return knowledge_article.find_active()


class KnowledgeService:
    def __init__(self, loader: Callable[[], list[dict]] = default_loader, ai=ai_service):
        self.loader = loader
        self.ai = ai

    def clear_cache(self) -> None:
        clear_cache()

    def get_articles(self) -> list[dict]:
        with _cache_lock:
            if time.time() - _cache['at'] < CACHE_SECONDS:
                return _cache['articles']
        articles = self.loader()
        with _cache_lock:
            _cache['at'] = time.time()
            _cache['articles'] = articles
        return articles

    def search(self, query: str, limit: int = 3) -> list[dict]:
        query_tokens = tokens(query)
        scored = [{'article': a, 'score': score(a, query_tokens)} for a in self.get_articles()]
        matches = [r for r in scored if r['score'] > 0]
        matches.sort(key=lambda r: r['score'], reverse=True)
        return matches[:limit]

    def answer(self, question: str, lang: str = 'en', history: list | None = None) -> dict:
        """Returns {'answer': str | None, 'articleIds': [str], 'via': 'ai' | 'kb' | None}."""
        results = self.search(question, 4)
        if not results:
            return {'answer': None, 'articleIds': [], 'via': None}
        ids = [str(r['article']['_id']) for r in results]
        if self.ai.is_enabled():
            text = self.ai.answer_from_knowledge(question, [r['article'] for r in results],
                                                 lang=lang, history=history or [])
            if text:
                return {'answer': text, 'articleIds': ids, 'via': 'ai'}
            # The AI found no answer in the KB (or is down): fall through to a strong keyword match only
        top = results[0]
        if top['score'] >= STRONG_MATCH_SCORE:
            return {'answer': top['article']['answer'], 'articleIds': [str(top['article']['_id'])], 'via': 'kb'}
        return {'answer': None, 'articleIds': ids, 'via': None}


knowledge_service = KnowledgeService()
