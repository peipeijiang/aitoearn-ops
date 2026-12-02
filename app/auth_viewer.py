"""Ephemeral, in-memory browser environments for manual authorization."""
import os
from urllib.parse import urlsplit


class ViewerBrowser:
    def __init__(self):
        self.playwright = self.browser = self.context = None

    async def start(self, url: str):
        if urlsplit(url).scheme != 'https' or not urlsplit(url).hostname:
            raise ValueError('invalid authorization destination')
        from playwright.async_api import async_playwright
        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(headless=True)
        context_options = {'viewport': {'width': 1024, 'height': 768}}
        proxy_server = os.getenv('OPS_AUTH_PROXY_SERVER', '').strip()
        if proxy_server:
            parsed = urlsplit(proxy_server)
            if (parsed.scheme not in {'http', 'https', 'socks5'} or not parsed.hostname or
                parsed.username is not None or parsed.password is not None or
                parsed.path not in {'', '/'} or parsed.query or parsed.fragment):
                raise ValueError('invalid authorization proxy configuration')
            proxy = {'server': proxy_server}
            username = os.getenv('OPS_AUTH_PROXY_USERNAME', '')
            password = os.getenv('OPS_AUTH_PROXY_PASSWORD', '')
            if username or password:
                if parsed.scheme == 'socks5':
                    raise ValueError('authenticated SOCKS proxies are not supported by Chromium')
                proxy.update(username=username, password=password)
            context_options['proxy'] = proxy
        self.context = await self.browser.new_context(**context_options)
        page = await self.context.new_page()
        await page.goto(url, wait_until='domcontentloaded', timeout=30000)

    def page(self):
        return self.context.pages[-1]

    async def screenshot(self):
        return await self.page().screenshot(type='jpeg', quality=65, timeout=10000)

    async def input(self, action):
        page = self.page()
        kind = action.get('type')
        if kind == 'click':
            x, y = action.get('x'), action.get('y')
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (0 <= x < 1024 and 0 <= y < 768):
                raise ValueError('invalid coordinates')
            await page.mouse.click(x, y)
        elif kind == 'drag':
            points = action.get('points')
            if not isinstance(points, list) or not 2 <= len(points) <= 200:
                raise ValueError('invalid drag')
            for point in points:
                if (not isinstance(point, list) or len(point) != 2 or
                    any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in point) or
                    not (0 <= point[0] < 1024 and 0 <= point[1] < 768)):
                    raise ValueError('invalid coordinates')
            await page.mouse.move(*points[0])
            await page.mouse.down()
            try:
                for point in points[1:]:
                    await page.mouse.move(*point)
            finally:
                await page.mouse.up()
        elif kind == 'text' and isinstance(action.get('text'), str) and len(action['text']) <= 2000:
            await page.keyboard.insert_text(action['text'])
        elif kind == 'key' and action.get('key') in {'Enter', 'Tab', 'Backspace', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Delete'}:
            await page.keyboard.press(action['key'])
        elif kind == 'scroll' and isinstance(action.get('delta'), (int, float)) and abs(action['delta']) <= 1000:
            await page.mouse.wheel(0, action['delta'])
        else:
            raise ValueError('invalid input')

    async def close(self):
        try:
            if self.context:
                await self.context.close()
        finally:
            try:
                if self.browser:
                    await self.browser.close()
            finally:
                if self.playwright:
                    await self.playwright.stop()


def create_viewer_browser():
    return ViewerBrowser()
