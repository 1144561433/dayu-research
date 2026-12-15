"""Network-restricted web surface; files and runner requests have separate owners."""
import base64
import hashlib
import hmac
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup
from starlette.concurrency import run_in_threadpool

from .data import Conflict, Repository
from .files import Files
from .render import render_markdown
from .auth import SESSION_SECONDS


AUDIO_TYPES = {'.m4a': 'audio/mp4', '.mp3': 'audio/mpeg'}


def recording_response(handle, media_type, byte_range):
    """Serve one byte range from the verified descriptor, never reopen by path."""
    size = os.fstat(handle.fileno()).st_size
    start, stop = 0, size
    headers = {'Accept-Ranges': 'bytes', 'Content-Disposition': 'inline'}
    # Ignore unsupported units and multipart ranges and serve the full resource.
    match = re.fullmatch(r'bytes=([0-9]{0,20})-([0-9]{0,20})', byte_range.strip(), re.I)
    partial = match and any(match.groups())
    if partial:
        first, last = match.groups()
        if first:
            start = int(first)
            if last:
                stop = min(size, int(last) + 1)
        else:
            start = max(0, size - int(last))
        if start >= stop:
            handle.close()
            return JSONResponse({'error': '录音范围无效'}, status_code=416,
                                headers={'Content-Range': f'bytes */{size}'})
        headers['Content-Range'] = f'bytes {start}-{stop - 1}/{size}'
    headers['Content-Length'] = str(stop - start)

    def chunks():
        with handle:
            handle.seek(start)
            remaining = stop - start
            while remaining:
                block = handle.read(min(65536, remaining))
                if not block:
                    break
                remaining -= len(block)
                yield block

    return StreamingResponse(chunks(), status_code=206 if partial else 200,
                             media_type=media_type, headers=headers)


def report_policy(template):
    # Only allow the renderer in the trusted template, never arbitrary output scripts.
    script, = re.findall(r'<script>(.*?)</script>', template.read_text(), re.S)
    checksum = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    return (f"default-src 'none'; script-src 'sha256-{checksum}'; style-src 'unsafe-inline'; "
            "media-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")


def create_app(settings, auth, client, port=8765):
    application = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    templates = Environment(loader=FileSystemLoader(Path(__file__).parent / 'templates'), autoescape=select_autoescape())
    repository = Repository(settings, auth.signing_key, client)
    library_dir = 'output/web/public-events'
    library_files = Files(settings.root, [library_dir])
    activity_sources = {}

    def page(name, request, **context):
        account = request.state.account
        return HTMLResponse(templates.get_template(name).render(csrf=account['csrf'] if account else '', account=account, **context))

    @application.middleware('http')
    async def boundary(request, call_next):
        if not request.client or not settings.network.permits_peer(request.client.host):
            return JSONResponse({'error': '访问来源不在允许网段'}, status_code=403)
        origin = settings.network.origin(request.scope, request.headers, port)
        if origin is None:
            return JSONResponse({'error': '不允许的访问主机'}, status_code=403)
        account = await run_in_threadpool(auth.session, request.cookies.get('research_session', ''))
        request.state.account = account
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            length = request.headers.get('content-length', '')
            if not length.isdigit() or int(length) > 200000:
                return JSONResponse({'error': '请求过大或缺少长度'}, status_code=413)
            if request.headers.getlist('origin') != [origin] or request.headers.get('content-type', '').split(';')[0] != 'application/json':
                return JSONResponse({'error': '只接受本站 JSON 操作'}, status_code=403)
            if request.url.path != '/login' and account and not hmac.compare_digest(request.headers.get('x-csrf-token', ''), account['csrf']):
                return JSONResponse({'error': '操作校验失败，请刷新页面'}, status_code=403)
        if request.url.path not in ('/login',) and not request.url.path.startswith('/static/') and not account:
            response = JSONResponse({'error': '请先登录'}, status_code=401) if request.url.path.startswith('/api/') else RedirectResponse('/login', status_code=303)
        else:
            response = await call_next(request)
        response.headers.setdefault('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        response.headers.update({'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'no-store', 'X-Frame-Options': 'DENY'})
        return response

    async def error(request, exc):
        code = 409 if isinstance(exc, Conflict) else 400
        return JSONResponse({'error': str(exc)}, status_code=code)

    for kind in (ValueError, OSError, KeyError, TypeError):
        application.add_exception_handler(kind, error)

    @application.get('/login')
    def login_page(request: Request):
        return page('login.html', request)

    @application.post('/login')
    async def login(request: Request):
        value = await request.json()
        if not isinstance(value, dict) or set(value) != {'username', 'password'}:
            return JSONResponse({'error': '请填写用户名和密码'}, status_code=400)
        token = await run_in_threadpool(auth.login, value['username'], value['password'])
        if token is None:
            return JSONResponse({'error': '用户名或密码不正确'}, status_code=401)
        response = JSONResponse({'ok': True})
        response.set_cookie('research_session', token, httponly=True, samesite='strict', max_age=SESSION_SECONDS, path='/')
        return response

    @application.post('/api/logout')
    def logout(request: Request):
        auth.logout(request.cookies.get('research_session', ''))
        response = JSONResponse({'ok': True})
        response.delete_cookie('research_session')
        return response

    @application.get('/')
    def home(request: Request):
        return page('index.html', request, protocols=settings.data['execution']['protocols'], execution_ready=bool(settings.data['execution']['provider']))

    @application.post('/api/password')
    async def change_password(request: Request):
        value = await request.json()
        if not isinstance(value, dict) or set(value) != {'current_password', 'new_password', 'confirmation'}:
            raise ValueError('无效的修改密码请求')
        if value['new_password'] != value['confirmation']:
            raise ValueError('两次输入的新密码不一致')
        await run_in_threadpool(auth.change_password, request.cookies.get('research_session', ''), value['current_password'], value['new_password'])
        response = JSONResponse({'ok': True})
        response.delete_cookie('research_session')
        return response

    @application.get('/api/companies')
    def companies(enabled: bool = True):
        return repository.watchlist(enabled)

    @application.post('/api/companies')
    async def change(request: Request):
        value = await request.json()
        if not isinstance(value, dict) or set(value) != {'name', 'enabled', 'version'}:
            raise ValueError('只能修改登记公司的启停状态。')
        return await run_in_threadpool(repository.set_enabled, value['name'], value['enabled'], value['version'])

    @application.get('/api/documents/{kind}')
    def documents(kind: str, company: str | None = None):
        return repository.documents(kind, company)

    @application.get('/api/activities')
    def activities():
        nonlocal activity_sources
        data = client.call('activities')
        sources = {}
        for row in data['items']:
            for material in row['materials']:
                path = material.pop('path')
                try:
                    signature = repository.files.sign(path)
                except ValueError:
                    continue
                sources[signature] = path
                material['url'] = '/activity-source/' + signature
        activity_sources = sources
        return data

    @application.get('/activity-source/{signature}')
    def activity_source(request: Request, signature: str):
        path = activity_sources.get(signature)
        if not path:
            raise ValueError('资料链接已失效，请刷新公司活动。')
        return read(request, path, signature)

    @application.get('/public-events/{name:path}')
    def event_page(request: Request, name: str):
        path = library_dir + '/' + name
        if re.fullmatch(r'[\w.-]+\.html', name):
            template = 'index.html' if name == 'index.html' else 'report.html'
            source = settings.contracts / 'src/web_transcript/templates' / template
            if settings.contracts == settings.root:
                source = Path(__file__).resolve().parents[1] / 'web_transcript/templates' / template
            try:
                content = library_files.read(path)
            except (ValueError, OSError):
                pass
            else:
                return HTMLResponse(content, headers={'Content-Security-Policy': report_policy(source)})
        elif re.fullmatch(r'assets/[\w.-]+/audio\.(?:m4a|mp3)', name):
            try:
                handle = library_files.open(path)
            except (ValueError, OSError):
                pass
            else:
                return recording_response(handle, AUDIO_TYPES[Path(name).suffix], request.headers.get('range', ''))
        return JSONResponse({'error': '未找到该活动页面或录音'}, status_code=404)

    @application.get('/api/plan')
    def plan():
        data = repository.plan()
        for item in data['items']:
            item['links'] = []
            for reference in item['references']:
                parts = urlsplit(reference)
                if parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password:
                    url = reference
                else:
                    try:
                        url = repository.files.url(reference)
                    except ValueError:
                        url = None
                item['links'].append({'label': reference, 'url': url})
        return data

    @application.get('/read')
    def read(request: Request, path: str, sig: str):
        repository.files.verify(path, sig)
        suffix = Path(path).suffix.lower()
        if suffix in ('.md', '.txt', '.json', '.xml', '.html', '.vtt'):
            raw = repository.files.read(path)
            content = raw.decode('utf-8', errors='replace')
            display = None
            if suffix == '.md':
                metadata = repository.document_info(path, raw)
                if metadata['kind'] in ('news', 'qualitative'):
                    display = metadata
                html, headings = render_markdown(content, path, repository.files, replace_title=bool(display and display['source_title'] is not None), company_toc=bool(display and display['kind'] == 'news'))
            else:
                from html import escape
                html, headings = '<pre>' + escape(content) + '</pre>', []
            return page('document.html', request, title=display['title'] if display else Path(path).stem, display=display, content=Markup(html), headings=headings)
        types = {'.pdf': 'application/pdf', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.webp': 'image/webp', '.zip': 'application/zip', '.csv': 'text/csv', '.xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', '.docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}
        if suffix in AUDIO_TYPES and path.startswith('1财报/'):
            return recording_response(repository.files.open(path), AUDIO_TYPES[suffix],
                                      request.headers.get('range', ''))
        if suffix not in types:
            raise ValueError('此文件类型不允许通过网站打开')
        handle = repository.files.open(path)
        def chunks():
            try:
                while content := handle.read(65536):
                    yield content
            finally:
                handle.close()
        from urllib.parse import quote
        return StreamingResponse(chunks(), media_type=types[suffix], headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(Path(path).name)})

    @application.get('/api/jobs')
    def jobs():
        return client.call('jobs')

    @application.post('/api/jobs')
    async def submit(request: Request):
        return await run_in_threadpool(client.call, 'submit', payload=await request.json())

    @application.get('/api/tasks')
    def tasks():
        return client.call('tasks')

    @application.post('/api/jobs/{job_id}/reconcile')
    async def reconcile(job_id: str, request: Request):
        value = await request.json()
        if value != {'confirmed': True}:
            raise ValueError('需明确确认已核对原执行结束')
        return await run_in_threadpool(client.call, 'reconcile', id=job_id, confirmed=True)

    @application.get('/api/jobs/{job_id}/log')
    def log(job_id: str, channel: str = 'stdout', offset: int = 0):
        return client.call('log', id=job_id, channel=channel, offset=offset)

    application.mount('/static', StaticFiles(directory=Path(__file__).parent / 'static'), name='static')
    return application
