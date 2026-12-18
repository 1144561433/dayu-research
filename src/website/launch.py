"""Trusted installation.

Generated sibling launch scripts enter Seatbelt before Python on macOS. Windows
has no equivalent, so its scripts run Python directly without a sandbox.
"""
import argparse
from datetime import datetime
import json
import locale
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sys
import tomllib
import uuid

from .config import Settings
from .auth import database_path, migrate_legacy
from .freeze import freeze_web_dependencies


SYSTEM_READ = ['/System', '/usr', '/bin', '/sbin', '/dev', '/etc', '/private/etc', '/Library/Apple',
               '/Library/Frameworks', '/Library/Preferences', '/opt/homebrew']
MACH = ['com.apple.logd', 'com.apple.system.logger', 'com.apple.system.notification_center',
        'com.apple.system.opendirectoryd.libinfo', 'com.apple.system.opendirectoryd.membership',
        'com.apple.bsd.dirhelper', 'com.apple.securityd.xpc', 'com.apple.trustd.agent',
        'com.apple.FontObjectsServer', 'com.apple.fonts']
FEATURES = ['apps', 'plugins', 'remote_plugin', 'hooks', 'browser_use', 'computer_use', 'multi_agent',
            'multi_agent_v2', 'code_mode', 'request_permissions_tool', 'skill_search', 'daemon_auto_start']

# macOS enters a generated Seatbelt profile before Python. Windows has no
# equivalent, so it installs and runs without a sandbox; everything below that
# only exists to build those profiles is skipped there.
SANDBOX = sys.platform == 'darwin'


def quote(value):
    return json.dumps(str(value), ensure_ascii=False)


def path_filter(path, recursive=True):
    return f'({"subpath" if recursive else "literal"} {quote(path)})'


def any_filter(entries):
    return '(require-any ' + ' '.join(entries) + ')'


def profile(read_dirs, read_files, write_dirs, write_files, write_patterns, ipc, port=None, unix_remote=None, local_ports=(), protected=(), extra_unix=(), mach_extra=(), metadata_files=(), outbound_sockets=(), loopback_only=True, internet=True):
    # dyld on this macOS opens the root directory during process initialization.
    # Literal '/', never subpath '/': no child contents are granted by this exception.
    reads = [path_filter(x) for x in read_dirs] + [path_filter(x, False) for x in [*read_files, '/']]
    writes = [path_filter(x) for x in write_dirs] + [path_filter(x, False) for x in [*write_files, '/dev/null']] + [f'(regex {quote(x)})' for x in write_patterns]
    metadata = set()
    metadata.update(str(x) for x in metadata_files)
    for value in [*read_dirs, *read_files, *write_dirs, *write_files]:
        metadata.update(str(p) for p in Path(value).parents)
    meta_filter = any_filter(reads + writes + [path_filter(x, False) for x in metadata])
    lines = ['(version 1)', '(allow default)',
             '(deny file-read-data (require-not ' + any_filter(reads + writes) + '))',
             '(deny file-read-metadata (require-not ' + meta_filter + '))',
             '(deny file-write* (require-not ' + any_filter(writes) + '))',
             '(deny appleevent-send)',
             '(deny mach-lookup (require-not ' + any_filter([f'(global-name {quote(x)})' for x in [*MACH, *mach_extra]]) + '))',
             '(deny mach-priv-task-port (require-not (target same-sandbox)))',
             '(deny process-info* (require-not (target same-sandbox)))',
             '(deny signal (require-not (target same-sandbox)))']
    if protected:
        lines.append('(deny file-write* ' + any_filter([path_filter(x) for x in protected]) + ')')
        # A read-only leaf can otherwise be replaced by renaming its writable parent.
        # Deny movement of every ancestor, without denying writes to auth/tmp siblings.
        ancestors = set()
        for value in protected:
            path = Path(value)
            ancestors.add(str(path))
            ancestors.update(str(parent) for parent in path.parents)
        lines.append('(deny file-write-unlink ' + any_filter([path_filter(x, False) for x in sorted(ancestors)]) + ')')
    unix = [f'(remote unix-socket {path_filter(ipc)})']
    binding = [f'(local unix-socket {path_filter(ipc)})']
    for path in extra_unix:
        unix.append(f'(remote unix-socket {path_filter(path)})')
        binding.append(f'(local unix-socket {path_filter(path)})')
    for path in outbound_sockets:
        unix.append(f'(remote unix-socket {path_filter(path, False)})')
    if port is not None:
        # Seatbelt host filters support only localhost or *, not IP/CIDR ranges.
        # Exact source CIDRs are enforced before every HTTP route by NetworkPolicy.
        binding.append(f'(local ip "{"localhost" if loopback_only else "*"}:{port}")')
    else:
        # Public internet is allowed for research; host control services are not.
        if internet:
            unix.extend([f'(remote ip "*:{p}")' for p in (53, 80, 443)])
        unix.extend([f'(remote ip "localhost:{int(p)}")' for p in local_ports])
        if unix_remote:
            unix.append(f'(remote unix-socket {path_filter(unix_remote, False)})')
        local_allowed = [f'(remote ip "localhost:{int(p)}")' for p in local_ports] + (['(remote ip "*:53")'] if internet else [])
        if local_allowed:
            lines.append(f'(deny network-outbound (require-all (remote ip "localhost:*") (require-not {any_filter(local_allowed)})))')
        else:
            lines.append('(deny network-outbound (remote ip "localhost:*"))')
    lines += ['(deny network-outbound (require-not ' + any_filter(unix) + '))',
              '(deny network-bind (require-not ' + any_filter(binding) + '))',
              '(deny network-inbound (require-not ' + any_filter(binding) + '))']
    return '\n'.join(lines) + '\n'


def toml_write(doc, prefix=''):
    lines, tables = [], []
    for key, value in doc.items():
        if not re.fullmatch('[A-Za-z0-9_-]+', key):
            raise ValueError('配置键无法安全写入 TOML')
        if isinstance(value, dict):
            tables.append((key, value))
        else:
            if value is None:
                continue
            lines.append(key + ' = ' + json.dumps(value, ensure_ascii=False))
    for key, value in tables:
        name = prefix + '.' + key if prefix else key
        lines.extend(['[' + name + ']', toml_write(value, name)])
    return '\n'.join(lines) + '\n'


def prepare_agent_home(source, provider, destination, shell_environment=None):
    """Copy selected model/auth only; never import host MCP, plugins, hooks or sessions."""
    source = Path(source).resolve(strict=True)
    selected = tomllib.loads((source / 'config.toml').read_text())
    if provider != 'business':
        selected.update(tomllib.loads((source / (provider + '.config.toml')).read_text()))
    keys = ('model', 'model_provider', 'model_reasoning_effort', 'model_reasoning_summary', 'model_verbosity', 'model_context_window', 'model_auto_compact_token_limit')
    doc = {key: selected[key] for key in keys if key in selected}
    model_provider = doc.get('model_provider', 'openai')
    entry = selected.get('model_providers', {}).get(model_provider)
    if entry:
        doc['model_providers'] = {model_provider: entry}
    doc.update(sandbox_mode='danger-full-access', approval_policy='never', web_search='live',
               features={**{key: False for key in FEATURES}, 'skip_host_skill_discovery': True})
    if shell_environment:
        doc['shell_environment_policy'] = {'inherit': 'core', 'ignore_default_excludes': False, 'set': shell_environment}
    destination.mkdir(parents=True)
    (destination / 'config.toml').write_text(toml_write(doc))
    if provider != 'business':
        (destination / (provider + '.config.toml')).write_text('')
    if (source / 'auth.json').is_file():
        shutil.copyfile(source / 'auth.json', destination / 'auth.json')
        (destination / 'auth.json').chmod(0o600)
    if (source / 'rules').is_dir():
        (destination / 'rules').mkdir()
        for rule in (source / 'rules').glob('*.rules'):
            if rule.is_symlink() or not rule.is_file() or rule.stat().st_nlink != 1:
                raise ValueError('规则只能是无别名的普通 .rules 文件')
            shutil.copyfile(rule, destination / 'rules' / rule.name)


def _cmd_quote(value):
    return '"' + str(value).replace('"', '""') + '"'


def windows_script(root, env, command):
    """Batch launcher for a role.

    Windows has no Seatbelt equivalent, so this starts Python directly with the
    role's environment. The batch file is written in the ANSI codepage because
    cmd.exe parses it under GetACP(), not UTF-8.
    """
    lines = ['@echo off', 'setlocal', 'cd /d ' + _cmd_quote(str(root))]
    lines += [f'set "{key}={value}"' for key, value in env.items()]
    lines.append(' '.join(_cmd_quote(part) for part in command))
    return '\n'.join(lines) + '\n'


def install(root, config, port=8765, provider=None, agent_source=None, local_ports=(), runtime_read=()):
    if sys.platform == 'darwin':
        if not Path('/usr/bin/sandbox-exec').exists():
            raise ValueError('正式启动框架需要 macOS Seatbelt；不会回退到无沙箱运行')
    elif sys.platform != 'win32':
        raise ValueError('正式启动框架目前只支持 macOS（Seatbelt 沙箱）与 Windows（不带沙箱）')
    if not SANDBOX:
        print('[注意] 本平台不使用沙箱：启动脚本以当前用户权限直接运行 Python，'
              '没有 macOS Seatbelt 的文件与网络限制。', file=sys.stderr)
    if not 1024 <= port <= 65535:
        raise ValueError('端口应在1024至65535之间')
    root = Path(root).resolve(strict=True)
    control = root / '.website-control'
    if control.is_symlink():
        raise ValueError('控制目录不能为符号链接')
    control.mkdir(mode=0o700, exist_ok=True)
    control.chmod(0o700)
    config = Path(config)
    if not config.exists() and not config.is_symlink():
        from src.research_tools.artifacts import write_bytes_new
        try:
            write_bytes_new(config, (root / 'config/website.sample.json').read_bytes())
        except FileExistsError:
            pass  # A concurrent install supplied the local configuration.
    settings = Settings.load(root, config)
    if provider:
        settings.data['execution']['provider'] = provider
        Settings(root, settings.data)
    remote = settings.data['execution']['scheduler']['remote']
    if remote and remote.startswith('unix://'):
        if not SANDBOX:
            raise ValueError('本平台没有 Unix socket，调度端点须使用 ws:// 地址')
        # Seatbelt matches the real Unix socket, not its mutable locator symlink.
        endpoint = Path(remote[len('unix://'):]).resolve(strict=True)
        import stat
        if not stat.S_ISSOCK(endpoint.stat().st_mode):
            raise ValueError('调度端点不是 Unix socket')
        settings.data['execution']['scheduler']['remote'] = 'unix://' + str(endpoint)
    elif remote and not remote.startswith(('ws://', 'wss://')):
        raise ValueError('调度端点须为 unix:// 或 ws:// 地址')
    # Keep private state out of output and reserve this subtree for frozen releases.
    releases = root / 'output/web/research'
    if any(path.is_symlink() for path in (root / 'output', releases.parent, releases)):
        raise ValueError('发布目录及其父目录不能为符号链接')
    reserved = Path(str(releases).casefold())
    for directory in settings.public_roots:
        public = Path(str((root / directory).resolve()).casefold())
        if public.is_relative_to(reserved) or reserved.is_relative_to(public):
            raise ValueError('网站发布目录不能与文档读取范围重叠')
    releases.mkdir(mode=0o700, parents=True, exist_ok=True)
    releases.chmod(0o700)
    migrate_legacy(control)
    release = releases / ('release-' + datetime.now().strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:8])
    release.mkdir(mode=0o700)
    shutil.copytree(Path(__file__).parent, release / 'website', ignore=shutil.ignore_patterns('__pycache__', 'tests', 'mockups', 'experiments'))
    freeze_web_dependencies(release / 'web-libs')
    for section in ('watchlist', 'disclosure_plan'):
        rel = settings.data[section]['contract_directory']
        shutil.copytree(root / rel, release / rel, ignore=shutil.ignore_patterns('__pycache__'))
    # The selector resolves its own contracts relative to __file__. Freeze its
    # small import closure beside them, without importing writable project code.
    source_root = Path(__file__).resolve().parents[2]
    for rel in ('src/tasks/company_scope.py', 'src/research_tools/artifacts.py',
                'src/research_tools/media.py', 'src/research_tools/media_common.py',
                'src/web_transcript/events.py',
                'src/web_transcript/library.py', 'src/web_transcript/site.py',
                'src/web_transcript/templates/index.html', 'src/web_transcript/templates/report.html',
                'src/tasks/material_catalog.py', 'src/tasks/ir_public_events/catalog.py',
                'src/tasks/financial_reports/meeting_catalog.py', 'src/tasks/financial_reports/meetings.py',
                'schemas/file_transactions.py', 'schemas/ir-public-events/v1.0.0/schema.json',
                'schemas/shareholder-meetings/v0.1.0/schema.json',
                'schemas/shareholder-meeting-catalog/v1.0.0/schema.json',
                'schemas/web-transcript/v1.0.0/site-config.schema.json',
                'schemas/web-transcript/v1.0.0/report-data.schema.json',
                'schemas/company-registry/v0.1.0/schema.json',
                'schemas/watchlist/v0.1.0/validate.py', 'schemas/watchlist/v0.1.0/schema.json'):
        target = release / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            shutil.copyfile(source_root / rel, target)
    (release / 'config.json').write_text(json.dumps(settings.data, ensure_ascii=False, indent=2))
    for name in ('web-state', 'agent-state', 'ipc', 'scheduler-state', 'scheduler-ipc'):
        (control / name).mkdir(mode=0o700, exist_ok=True)
    for role in ('ipc', 'scheduler-ipc'):
        path = control / role / 'token'
        if not path.exists():
            path.write_text(secrets.token_urlsafe(32))
            path.chmod(0o600)
    bridge_state = control / 'scheduler-state'
    bridge_home = bridge_state / 'codex'
    bridge_home.mkdir(exist_ok=True)
    (bridge_home / 'config.toml').write_text(toml_write({'sandbox_mode': 'read-only', 'approval_policy': 'never',
        'features': {**{name: False for name in FEATURES}, 'skip_host_skill_discovery': True}}))
    agent_state = control / 'agent-state'
    agent_home = None
    selected_provider = settings.data['execution']['provider']
    if selected_provider:
        if not agent_source:
            raise ValueError('执行 provider 已配置，请显式提供 --agent-source（只复制所选模型与身份）')
        agent_home = agent_state / ('codex-' + release.name)
        if SANDBOX:
            bootstrap = {'TMPDIR': str(agent_state / 'tmp') + '/', 'TMPPREFIX': str(agent_state / 'tmp/zsh'),
                         'CODEX_HOME': str(agent_home), 'CODEX_SQLITE_HOME': str(agent_home),
                         'AGENT_SANDBOX_CODEX_HOME': str(agent_home), 'AGENT_TOOLS_FILE': str(release / 'tools/agent-tools.zsh'),
                         'AGENT_SANDBOX_ENDPOINT_HELPER': str(release / 'tools/agent-endpoint.py'), 'CODEX_CA_CERTIFICATE': '/etc/ssl/cert.pem'}
        else:
            bootstrap = {'TEMP': str(agent_state / 'tmp'), 'TMP': str(agent_state / 'tmp'),
                         'CODEX_HOME': str(agent_home), 'CODEX_SQLITE_HOME': str(agent_home), 'PYTHONUTF8': '1'}
        prepare_agent_home(agent_source, selected_provider, agent_home, bootstrap)
    tools = release / 'tools'
    tools.mkdir()
    for name in ('codex-agent-run', 'agent-endpoint.py', 'agent-run-result.py', 'agent-endpoints.defaults.json'):
        source = shutil.which(name) or str(Path.home() / '.local/bin' / name)
        if Path(source).is_file():
            shutil.copyfile(source, tools / name)
            (tools / name).chmod(0o500)
    launcher = Path(os.environ.get('AGENT_TOOLS_FILE', str(Path.home() / '.config/zsh/agent-tools.zsh')))
    if launcher.is_file():
        shutil.copyfile(launcher, tools / 'agent-tools.zsh')
    runner = tools / 'codex-agent-run'
    codex = shutil.which('codex') or ('/opt/homebrew/bin/codex' if SANDBOX else 'codex')
    if selected_provider and not runner.is_file():
        raise ValueError('缺少已安装的 codex-agent-run')
    runtime = {'root': str(root), 'control': str(control), 'release': str(release), 'port': port,
               'web_python': str(Path(sys.executable).resolve()),
               'runner': str(runner), 'codex': codex, 'agent_home': str(agent_home) if agent_home else None}
    (release / 'runtime.json').write_text(json.dumps(runtime, indent=2))
    (release / 'entry.py').write_text('import sys\nfrom pathlib import Path\nrelease=Path(__file__).parent\nif sys.argv[1] in ("web","scheduler-bridge"):\n sys.path.insert(0,str(release/"web-libs"))\nsys.path.insert(0,str(release))\nfrom website.entry import main\nmain()\n')
    exceptions = []
    for value in runtime_read:
        path = Path(value).resolve(strict=True)
        if path in (Path('/'), Path.home(), root) or path in root.parents or path in Path.home().parents:
            raise ValueError('运行依赖例外不能开放整个项目、主目录或其祖先')
        exceptions.append(str(path))
    runtime['runtime_read_exceptions'] = exceptions
    (release / 'runtime.json').write_text(json.dumps(runtime, indent=2))
    common = [str(release), str(root / '.venv'), str((root / '.venv').resolve()), *SYSTEM_READ, str(Path(sys.executable).resolve().parent.parent)]
    web_dirs = [str(root / path) for path in settings.public_roots] + [str(control / 'web-state')]
    web_dirs.append(str(root / 'output/web/public-events'))
    web_files = [str(settings.path(x)) for x in ('watchlist', 'disclosure_plan')] + [str(control / 'ipc/token'), str(control / 'ipc/broker.sock'), str(settings.path('watchlist').parent)]
    writable, patterns = [], []
    if settings.shared_watchlist:
        watch = settings.path('watchlist')
        writable = [str(watch), str(watch.with_name('.' + watch.name + '.lock'))]
        patterns = ['^' + re.escape(str(watch.with_name('.' + watch.name + '.website-'))) + '[a-f0-9]+$']
    web_common = [str(release), *SYSTEM_READ, str(Path(runtime['web_python']).parent.parent)]
    web_profile = profile(web_common + web_dirs, web_files, [str(control / 'web-state')],
                          writable, patterns,
                          control / 'ipc/broker.sock', port=port, loopback_only=settings.network.loopback_only)
    agent_dirs = [str(root / name) for name in ('1财报', 'config', 'data', 'handbook', 'orch', 'records', 'output', 'schemas', 'src', '.venv')]
    remote = settings.data['execution']['scheduler']['remote']
    remote_path = remote[len('unix://'):] if remote and remote.startswith('unix://') else None
    bridge_socket, bridge_token = control / 'scheduler-ipc/bridge.sock', control / 'scheduler-ipc/token'
    protected = [releases, control / 'ipc/token']
    if agent_home:
        protected += [agent_home / 'config.toml', agent_home / (selected_provider + '.config.toml'), agent_home / 'rules']
    a_profile = profile(common + agent_dirs + exceptions + [str(agent_state), str(control / 'ipc')],
                        # Native Codex opens ancestor directory descriptors when locating
                        # the workspace. Grant directory nodes, never recursive contents.
                        [str(root / 'AGENTS.md'), str(root / 'requirements.txt'), str(root), *map(str, root.parents), str(bridge_socket), str(bridge_token), str(bridge_socket.parent)],
                        agent_dirs + [str(agent_state), str(control / 'ipc')], [str(root / 'requirements.txt')], [],
                        control / 'ipc', unix_remote=str(bridge_socket), local_ports=local_ports, protected=protected + [bridge_token], extra_unix=[agent_state],
                        mach_extra=['com.apple.SystemConfiguration.configd', 'com.apple.SecurityServer'],
                        metadata_files=['/var', '/var/run', '/private/var/run', '/Library/Keychains', '/Library/Keychains/System.keychain',
                                        '/private/var/run/mDNSResponder', '/private/var/run/systemkeychaincheck.socket', '/private/var/run/systemkeychaincheck.done'],
                        outbound_sockets=['/private/var/run/mDNSResponder', '/private/var/run/systemkeychaincheck.socket'])
    if SANDBOX:
        (release / 'web.sb').write_text(web_profile)
        (release / 'agent.sb').write_text(a_profile)
    bridge_profile = profile(web_common + [str(bridge_state)],
        [str(bridge_token), str(root), *map(str, root.parents)] + ([remote_path, *map(str, Path(remote_path).parents)] if remote_path else []),
        [str(bridge_state), str(control / 'scheduler-ipc')], [], [], control / 'scheduler-ipc', unix_remote=remote_path,
        protected=[release, bridge_token, bridge_home / 'config.toml'], internet=False)
    if SANDBOX:
        (release / 'scheduler-bridge.sb').write_text(bridge_profile)
    for role, profile_name, home in [('web', 'web.sb', control / 'web-state'), ('agent', 'agent.sb', agent_state), ('scheduler-bridge', 'scheduler-bridge.sb', bridge_state)]:
        (home / 'tmp').mkdir(exist_ok=True)
        if SANDBOX:
            env = {'HOME': str(home), 'PATH': str(root / '.venv/bin') + ':' + str(tools) + ':/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin',
                   'TMPDIR': str(home / 'tmp') + '/', 'TMPPREFIX': str(home / 'tmp/zsh'), 'PYTHONDONTWRITEBYTECODE': '1', 'CODEX_CA_CERTIFICATE': '/etc/ssl/cert.pem',
                   'AGENT_TOOLS_FILE': str(tools / 'agent-tools.zsh'), 'AGENT_SANDBOX_ENDPOINT_HELPER': str(tools / 'agent-endpoint.py')}
            if agent_home:
                env['AGENT_SANDBOX_CODEX_HOME'] = str(agent_home)
                env['CODEX_HOME'] = str(agent_home)
                env['CODEX_SQLITE_HOME'] = str(agent_home)
            if role == 'scheduler-bridge':
                env.update(PATH='/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin', CODEX_HOME=str(bridge_home), CODEX_SQLITE_HOME=str(bridge_home))
                env.pop('AGENT_SANDBOX_CODEX_HOME', None)
            python = [runtime['web_python'], '-I', '-S', '-B'] if role in ('web', 'scheduler-bridge') else [str(root / '.venv/bin/python'), '-I', '-B']
            command = ['/usr/bin/sandbox-exec', '-f', str(release / profile_name), '/usr/bin/env', '-i'] + [key + '=' + value for key, value in env.items()] + python + [str(release / 'entry.py'), role, str(release / 'runtime.json')]
            script = '#!/bin/sh\nset -eu\numask 077\ncd ' + shlex.quote(str(root)) + '\nexec ' + shlex.join(command) + '\n'
            name, encoding = 'start-' + role, 'utf-8'
        else:
            # No Seatbelt here: set only what the roles need and inherit the rest.
            # PYTHONUTF8 keeps text IO on UTF-8 instead of the ANSI codepage.
            env = {'HOME': str(home), 'USERPROFILE': str(home),
                   'PATH': str(root / '.venv/Scripts') + ';' + str(tools) + ';' + os.environ.get('PATH', ''),
                   'TEMP': str(home / 'tmp'), 'TMP': str(home / 'tmp'),
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUTF8': '1'}
            if agent_home:
                env['CODEX_HOME'] = str(agent_home)
                env['CODEX_SQLITE_HOME'] = str(agent_home)
            if role == 'scheduler-bridge':
                system = os.environ.get('SystemRoot', r'C:\Windows')
                env.update(PATH=str(tools) + ';' + system + r'\system32;' + system,
                           CODEX_HOME=str(bridge_home), CODEX_SQLITE_HOME=str(bridge_home))
            python = [runtime['web_python'], '-I', '-S', '-B'] if role in ('web', 'scheduler-bridge') else [str(root / '.venv/Scripts/python.exe'), '-I', '-B']
            command = python + [str(release / 'entry.py'), role, str(release / 'runtime.json')]
            script = windows_script(root, env, command)
            name, encoding = 'start-' + role + '.cmd', locale.getencoding()
        temporary = control / ('.start-' + role)
        temporary.write_text(script, encoding=encoding)
        if SANDBOX:
            temporary.chmod(0o700)
        os.replace(temporary, control / name)
    (control / 'current').write_text(str(release))
    return runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path.cwd())
    parser.add_argument('--config', type=Path)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--provider')
    parser.add_argument('--agent-source', type=Path)
    parser.add_argument('--allow-local-port', action='append', type=int, default=[])
    parser.add_argument('--runtime-read', action='append', type=Path, default=[])
    args = parser.parse_args()
    result = install(args.root, args.config or args.root / 'config/website.json', args.port, args.provider, args.agent_source, args.allow_local_port, args.runtime_read)
    print('安装完成。按顺序分别运行：')
    suffix = '' if SANDBOX else '.cmd'
    for role in ('scheduler-bridge', 'agent', 'web'):
        print(str(Path(result['control']) / ('start-' + role + suffix)))
    policy = Settings.load(args.root, Path(result['release']) / 'config.json', result['release']).network
    host = policy.listen_host
    if host in ('0.0.0.0', '::'):
        host = '<这台Mac的实际IP>' if SANDBOX else '<这台电脑的实际IP>'
    elif ':' in host:
        host = '[' + host + ']'
    print('访问：http://' + host + ':' + str(result['port']) + '（来源须在允许网段内）')
    print('账号凭据（加盐哈希）：' + str(database_path(result['control'])))


if __name__ == '__main__':
    main()
