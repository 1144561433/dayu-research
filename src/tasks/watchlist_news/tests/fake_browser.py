"""Deterministic public-page fixtures; no browser process or network access."""
import asyncio
from types import SimpleNamespace


class BrowserFixture:
    def __init__(self, delay=0.003):
        self.delay = delay
        self.active = {'headless': 0, 'normal': 0}
        self.maximum = dict(self.active)
        self.order = []
        self.launches = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    @property
    def chromium(self):
        return self

    async def launch(self, **kwargs):
        mode = 'headless' if kwargs['headless'] else 'normal'
        self.launches.append(mode)
        return Browser(self, mode)


class Browser:
    def __init__(self, fixture, mode):
        self.fixture, self.mode = fixture, mode

    async def new_page(self):
        return Page(self.fixture, self.mode)

    async def close(self):
        pass


class Page:
    def __init__(self, fixture, mode):
        self.fixture, self.mode = fixture, mode
        self.url = ''

    async def goto(self, url, **kwargs):
        self.url = url
        self.fixture.order.append((url, self.mode))
        self.fixture.active[self.mode] += 1
        self.fixture.maximum[self.mode] = max(self.fixture.maximum[self.mode], self.fixture.active[self.mode])
        await asyncio.sleep(self.fixture.delay)
        if 'exception' in url:
            raise RuntimeError('fixture target failure')
        return SimpleNamespace(status=403 if self.blocked else 200)

    @property
    def blocked(self):
        return 'blocked' in self.url or ('fallback' in self.url and self.mode == 'headless')

    def locator(self, selector):
        return self

    async def inner_text(self, **kwargs):
        if self.blocked:
            return 'Access denied ' + 'restricted ' * 30
        return 'Navigation\n2026-10-27T07:00:00+08:00\nFixture original quotation. ' + 'Article facts. ' * 30

    async def content(self):
        return '<html><meta property="article:published_time" content="2026-10-27T07:00:00+08:00"><article>Fixture body</article></html>'

    async def title(self):
        return 'Access denied' if self.blocked else 'Fixture article'

    async def wait_for_url(self, *args, **kwargs):
        raise asyncio.TimeoutError('fixture unresolved redirect')

    async def evaluate_all(self, *args):
        return []

    async def close(self):
        self.fixture.active[self.mode] -= 1


async def ready_fixture(page, target):
    await asyncio.sleep(0.002)
    return dict(selected=True, stable=True, semantic_review_required=True)
