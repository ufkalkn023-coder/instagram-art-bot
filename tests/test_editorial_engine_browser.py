"""The slide renderer can borrow an existing Chromium instead of starting its own."""
from __future__ import annotations

from src.editorial_slides.engine import Renderer


class _Page:
    def __init__(self):
        self.routes = []

    def route(self, pattern, handler):
        self.routes.append(pattern)


class _Context:
    def __init__(self):
        self.closed = False
        self.page = _Page()

    def new_page(self):
        return self.page

    def close(self):
        self.closed = True


class _Browser:
    def __init__(self):
        self.contexts = []
        self.closed = False

    def new_context(self, **kw):
        self.kw = kw
        ctx = _Context()
        self.contexts.append(ctx)
        return ctx

    def close(self):
        self.closed = True


def test_borrowed_browser_is_not_closed_and_gets_its_own_context(tmp_path):
    browser = _Browser()
    with Renderer(tmp_path, browser=browser) as r:
        assert r.page is browser.contexts[0].page
        assert browser.kw["viewport"] == {"width": 1080, "height": 1350}
        assert browser.kw["device_scale_factor"] == 1
        assert browser.contexts[0].page.routes == ["**/*"]  # local files only
    assert browser.contexts[0].closed is True
    assert browser.closed is False
