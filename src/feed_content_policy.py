"""Automatic editorial is the regular Feed; legacy mode is explicit."""
import os

from src.feed_content import PreparedFeedContent


def resolve_content_mode(value=None):
    mode = value if value is not None else os.environ.get('ARTFOLIO_FEED_CONTENT_MODE', 'automatic')
    if mode not in {'automatic', 'legacy'}:
        raise ValueError('Feed content mode must be automatic or legacy')
    return mode


def is_automatic_editorial_content(content):
    return isinstance(content, PreparedFeedContent)
