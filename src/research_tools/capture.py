"""Capture explicit public sources; review dates and disclosure status separately."""
import argparse
import asyncio
import hashlib
import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup


SETTINGS_PATH = Path(__file__).resolve().parents[2] / 'config' / 'setting.json'
SETTINGS_SAMPLE = SETTINGS_PATH.with_suffix('.sample.json')


def stamp():
    return datetime.now(timezone.utc).isoformat()


def target_identity(target):
    metadata = {'attempts', 'reviewed', 'access_ok', 'blocker'}
    request = {**{k: v for k, v in target.items() if k not in metadata},
            'method': target.get('method', 'GET'), 'kind': target.get('kind', 'html'),
            'data': target.get('data')}
    return json.dumps(request, sort_keys=True)


def save_access(path, results):
    """Replace the serial task's ledger only after a complete durable write."""
    fd, temporary = tempfile.mkstemp(prefix='.access-', dir=path.parent)
    encoded = json.dumps(results, ensure_ascii=False, indent=2) + '\n'
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        if path.read_text(encoding='utf-8') != encoded:
            raise ValueError('抓取账本保存读回不一致')
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def save(directory, suffix, data):
    path = directory / 'originals' / (uuid.uuid4().hex + suffix)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as handle:
        handle.write(data)
    return {'path': str(path.relative_to(directory)), 'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}


class URLPolicyError(ValueError):
    pass


def allowed_url(url):
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
        raise URLPolicyError('只接受公开HTTP(S)入口')
    return parsed.hostname.lower().removesuffix('.')


def ensure_settings():
    """Publish a complete blank template once, without replacing local credentials."""
    if SETTINGS_PATH.exists() or SETTINGS_PATH.is_symlink():
        return SETTINGS_PATH
    template = SETTINGS_SAMPLE.read_bytes()
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=SETTINGS_PATH.parent, prefix='.setting-')
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as temp:
            temp.write(template)
        try:
            os.link(temporary, SETTINGS_PATH)
        except FileExistsError:
            pass  # Another process created the local file first.
    finally:
        temporary.unlink()
    return SETTINGS_PATH


def sec_agent():
    try:
        settings = json.loads(ensure_settings().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return ''
    value = settings.get('SEC_USER_AGENT') if isinstance(settings, dict) else None
    return value.strip() if isinstance(value, str) else ''


class SECConfigurationError(ValueError):
    pass


def request_headers(url):
    host = allowed_url(url)
    if host == 'sec.gov' or host.endswith('.sec.gov'):
        agent = sec_agent()
        if not agent:
            raise SECConfigurationError('SEC_USER_AGENT缺失')
        return {'User-Agent': agent}
    return {}


def http_capture(target):
    """One isolated HTTP capture. Use HTTPCaptureBatch for an explicit shared batch."""
    with requests.Session() as session:
        return _http_capture(target, session)


class HTTPCaptureBatch:
    """Sequential, caller-scoped connection/cookie lifetime; never a global pool.

    Use one instance only for targets authorized to share a session. Each redirect
    still passes the same URL/SEC header checks as an isolated capture.
    """
    def __enter__(self):
        self.session = requests.Session()
        return self

    def capture(self, target):
        if getattr(self, 'session', None) is None:
            raise ValueError('HTTPCaptureBatch must be used inside its context')
        return _http_capture(target, self.session)

    def __exit__(self, *_):
        self.session.close()
        self.session = None


def _http_capture(target, session):
    url, method, data = target['url'], target.get('method', 'GET'), target.get('data')
    for _ in range(11):
        response = session.request(method, url, data=data, headers=request_headers(url),
                                   timeout=25, allow_redirects=False)
        if response.status_code not in (301, 302, 303, 307, 308) or 'Location' not in response.headers:
            return response
        url = urljoin(url, response.headers['Location'])
        response.close()
        if response.status_code in (301, 302, 303):
            method, data = 'GET', None
    raise requests.TooManyRedirects('官方入口重定向超过10次')



class ChildCDPSession:
    """Public CDP nested-session transport for paused cross-process frames."""
    def __init__(self, parent, session_id):
        self.parent, self.session_id = parent, session_id
        self.handlers, self.pending = {}, {}
        self.sequence = 0

    def on(self, method, callback):
        self.handlers[method] = callback

    async def send(self, method, params=None):
        self.sequence += 1
        command_id = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[command_id] = future
        try:
            await self.parent.send('Target.sendMessageToTarget', {
                'sessionId': self.session_id,
                'message': json.dumps({'id': command_id, 'method': method, 'params': params or {}})})
            return await asyncio.wait_for(future, timeout=5)
        finally:
            self.pending.pop(command_id, None)

    async def receive(self, message):
        if 'id' in message:
            future = self.pending.get(message['id'])
            if future and not future.done():
                if 'error' in message:
                    future.set_exception(RuntimeError('子目标CDP命令失败'))
                else:
                    future.set_result(message.get('result', {}))
        elif message.get('method') in self.handlers:
            await self.handlers[message['method']](message.get('params', {}))


SEC_FETCH_PATTERNS = [
    {'urlPattern': '*', 'requestStage': 'Request'},
    {'urlPattern': '*', 'requestStage': 'Response'}]


async def install_sec_guard(session, row):
    children = {}

    async def identify(event):
        try:
            try:
                if 'responseStatusCode' in event:
                    if event['responseStatusCode'] in (301, 302, 303, 307, 308):
                        location = next((h['value'] for h in event.get('responseHeaders', [])
                                         if h['name'].lower() == 'location'), None)
                        if location is not None:
                            request_headers(urljoin(event['request']['url'], location))
                    await session.send('Fetch.continueRequest', {'requestId': event['requestId']})
                    return
                identity = request_headers(event['request']['url'])
            except (SECConfigurationError, URLPolicyError) as exc:
                row['blocker'] = str(exc)
                await session.send('Fetch.failRequest', {
                    'requestId': event['requestId'], 'errorReason': 'BlockedByClient'})
                return
            if not identity:
                await session.send('Fetch.continueRequest', {'requestId': event['requestId']})
                return
            headers = {k: v for k, v in event['request']['headers'].items()
                       if k.lower() != 'user-agent'}
            headers.update(identity)
            await session.send('Fetch.continueRequest', {
                'requestId': event['requestId'],
                'headers': [{'name': k, 'value': str(v)} for k, v in headers.items()]})
        except Exception as exc:
            # Leave the request paused if protection failed; never log request headers.
            row.update(blocker='浏览器请求保护失败', error_type=type(exc).__name__)

    async def attached(event):
        child = ChildCDPSession(session, event['sessionId'])
        children[event['sessionId']] = child
        try:
            await install_sec_guard(child, row)
            await child.send('Runtime.runIfWaitingForDebugger')
        except Exception as exc:
            # A child cannot run before its own Fetch and recursive attachment are ready.
            row.update(blocker='浏览器请求保护失败', error_type=type(exc).__name__)

    async def received(event):
        child = children.get(event['sessionId'])
        if child:
            await child.receive(json.loads(event['message']))

    session.on('Fetch.requestPaused', identify)
    session.on('Target.attachedToTarget', attached)
    session.on('Target.receivedMessageFromTarget', received)
    await session.send('Fetch.enable', {'patterns': SEC_FETCH_PATTERNS})
    await session.send('Target.setAutoAttach', {
        'autoAttach': True, 'waitForDebuggerOnStart': True, 'flatten': False,
        # Worker requests use the owning frame's Fetch session; Worker targets
        # themselves have no Fetch domain. OOPIFs need their own guarded session.
        'filter': [{'type': 'iframe'}, {'exclude': True}]})

def html_fields(directory, html, url):
    soup = BeautifulSoup(html, 'html.parser')
    title = soup.title.get_text(' ', strip=True) if soup.title else ''
    base = soup.select_one('base[href]')
    base_url = urljoin(url, base['href']) if base else url
    links = [{'text': a.get_text(' ', strip=True), 'url': urljoin(base_url, a['href'])} for a in soup.select('a[href]')]
    for tag in soup(['script', 'style']):
        tag.decompose()
    text = soup.get_text('\n', strip=True)
    return {'title': title, 'text': save(directory, '.txt', text.encode()),
            'links': save(directory, '.links.json', json.dumps(links, ensure_ascii=False).encode())}


def blocked(title, text):
    return any(x in (title + text[:3000]).lower() for x in
               ('access denied', 'just a moment', 'verify you are human', 'page not found', '安全验证', '页面不存在'))


def mach_launch_denied(error):
    """TargetClosedError alone also occurs on unrelated failures."""
    message = str(error)
    return all(token in message for token in (
        'MachPortRendezvousServer', 'bootstrap_check_in', 'Permission denied (1100)'
    ))


class BrowserLaunchBlocked(RuntimeError):
    """The local environment denied Chrome's Mach port registration."""


class BrowserPool:
    """One lazy browser per mode for a batch; each target gets a fresh context."""
    def __init__(self):
        self.manager = self.playwright = None
        self.browsers = {}
        self.launch_blocker = None

    async def get(self, headless):
        if self.playwright is None:
            from playwright.async_api import async_playwright
            self.manager = async_playwright()
            self.playwright = await self.manager.__aenter__()
        browser = self.browsers.get(headless)
        if browser is not None and not browser.is_connected():
            self.browsers.pop(headless)
            browser = None
        if browser is None:
            if self.launch_blocker:
                raise BrowserLaunchBlocked(self.launch_blocker + '，本批次跳过重复启动')
            try:
                browser = await self.playwright.chromium.launch(channel='chrome', headless=headless)
            except Exception as exc:
                if not mach_launch_denied(exc):
                    raise
                self.launch_blocker = '本机 Chrome 启动受阻：Mach 端口注册权限被拒 (1100)'
                raise BrowserLaunchBlocked(self.launch_blocker) from None
            self.browsers[headless] = browser
        return browser

    async def close(self):
        # Attempt all cleanup even if closing one mode fails. A close failure
        # remains an execution error, never an excuse to repeat saved targets.
        errors = []
        for browser in self.browsers.values():
            try:
                await browser.close()
            except Exception as exc:
                errors.append(exc)
        self.browsers.clear()
        if self.playwright is not None:
            try:
                await self.manager.__aexit__(None, None, None)
            except Exception as exc:
                errors.append(exc)
            self.playwright = self.manager = None
        if errors:
            raise errors[0]


async def browser_capture(directory, url, headless, *, pool=None):
    if pool is None:
        owned = BrowserPool()
        result = None
        try:
            result = await browser_capture(directory, url, headless, pool=owned)
            return result
        finally:
            try:
                await owned.close()
            except Exception as exc:
                if result is None:
                    raise
                result['cleanup_error_type'] = type(exc).__name__
    row = {'method': 'headless' if headless else 'normal', 'started_at': stamp(), 'retrieved_at': None, 'access_ok': False}
    page = None
    try:
        allowed_url(url)
        browser = await pool.get(headless)
        # Browser.new_page creates a separate context, closed with this page;
        # cookies, storage and request guards do not leak between target pages.
        page = await browser.new_page(service_workers='block')
        session = await page.context.new_cdp_session(page)
        await install_sec_guard(session, row)
        response = await page.goto(url, wait_until='domcontentloaded', timeout=25000)
        await page.wait_for_timeout(2000 if headless else 3500)
        html = await page.content()
        text = await page.locator('body').inner_text(timeout=8000)
        row['retrieved_at'] = stamp()
        row.update(save(directory, '.html', html.encode()), **html_fields(directory, html, page.url),
                   final_url=page.url, status=response.status if response else None)
        row['access_ok'] = (not row.get('blocker') and bool(text.strip())
                            and not blocked(row['title'], text) and (row['status'] or 0) < 400)
    except (SECConfigurationError, URLPolicyError, BrowserLaunchBlocked) as exc:
        row['blocker'] = str(exc)
    except Exception as exc:
        row['error_type'] = type(exc).__name__
    finally:
        if page is not None:
            try:
                await page.close()
            except Exception as exc:
                row['cleanup_error_type'] = type(exc).__name__
    return row


def capture(directory, target, *, browser_run=None):
    allowed_url(target['url'])
    result = {**target, 'attempts': [], 'reviewed': False}
    row = {'method': target.get('method', 'GET'), 'started_at': stamp(), 'retrieved_at': None, 'access_ok': False}
    try:
        response = http_capture(target)
        row.update(save(directory, '.json' if target.get('kind') == 'json' else '.html', response.content),
                   retrieved_at=stamp(), status=response.status_code, final_url=response.url)
        if target.get('kind') == 'json':
            response.json()
            row['access_ok'] = response.ok
        else:
            row.update(html_fields(directory, response.text, response.url))
            body = (directory / row['text']['path']).read_text()
            row['access_ok'] = response.ok and bool(body.strip()) and not blocked(row['title'], body)
    except (SECConfigurationError, URLPolicyError) as exc:
        row['blocker'] = str(exc)
    except Exception as exc:
        row['error_type'] = type(exc).__name__
    result['attempts'].append(row)
    if not row['access_ok'] and not row.get('blocker') and target.get('kind') != 'json' and row['method'] == 'GET':
        for headless in (True, False):
            row = (browser_run(directory, target['url'], headless) if browser_run else
                   asyncio.run(browser_capture(directory, target['url'], headless)))
            result['attempts'].append(row)
            if row['access_ok'] or row.get('blocker'):
                break
    if row.get('blocker'):
        result['blocker'] = row['blocker']
    result['access_ok'] = row['access_ok']
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--targets', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    targets = json.loads(args.targets.read_text())
    names = [x['name'] for x in targets]
    if len(set(names)) != len(names):
        raise ValueError('目标名称重复')
    for target in targets:
        allowed_url(target['url'])
        if target.get('method', 'GET') not in ('GET', 'POST'):
            raise ValueError('请求方法仅接受GET或公开查询POST')
    args.output.mkdir(parents=True, exist_ok=True)
    dest = args.output / 'access.json'
    results = json.loads(dest.read_text()) if dest.exists() else []
    # A single event loop owns the lazy pool across targets. HTTP-only and
    # fully resumed runs do not import Playwright or start any browser.
    with asyncio.Runner() as runner:
        pool = BrowserPool()
        def run_browser(directory, url, headless):
            return runner.run(browser_capture(directory, url, headless, pool=pool))
        try:
            for target in targets:
                existing = [x for x in results if x['name'] == target['name']]
                if existing:
                    if any(target_identity(x) != target_identity(target) for x in existing):
                        raise ValueError('已执行目标发生变更；使用新目标名称保留原证据')
                    continue
                results.append(capture(args.output, target, browser_run=run_browser))
                save_access(dest, results)
                print(target['name'], 'captured' if results[-1]['access_ok'] else 'blocked', flush=True)
        finally:
            runner.run(pool.close())


if __name__ == '__main__':
    main()
