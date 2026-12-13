"""A-only projection of registered identities. Never publish registry documents."""
import json
from pathlib import PurePosixPath

from src.tasks.company_scope import select, match_legacy_company

from .files import Files


def company_scope(settings):
    directory = 'records/companies'
    watch = settings.data['watchlist']['path']
    gate = Files(settings.root, [directory], [watch])

    # Give select its usual path interface, but open every file through the
    # site's descriptor gate. Do not follow aliases or hide directory errors.
    watch_bytes = None

    class Input(PurePosixPath):
        def glob(self, pattern):
            gate.check_directory(str(self))
            return (self / path.name for path in (settings.root / self).glob(pattern))

        def read_bytes(self):
            nonlocal watch_bytes
            raw = gate.read(str(self))
            if str(self) == watch:
                watch_bytes = raw
            return raw

        def is_symlink(self):
            return (settings.root / self).is_symlink()

    try:
        scope = select(Input(directory), Input(watch))
        if watch_bytes is None and watch != 'config/watchlist.json':
            raise FileNotFoundError
        # Only resolve legacy rows relevant to re-enabling or explicit report
        # aliases. They never add an issuer or provide the displayed identity.
        by_name = {c['name']: c for c in scope['companies']}
        disabled_ids = {}
        prefixes = settings.data['transcript'].get('company_prefixes', {})
        overrides = {}
        prefix_conflict = False
        if watch_bytes is not None:
            for row in json.loads(watch_bytes).get('companies', []):
                cid = row['company_id']
                if row['enabled'] and cid not in prefixes:
                    continue
                try:
                    name = match_legacy_company(row, by_name)
                except ValueError:
                    # select has already validated every disabled identity.
                    # Ambiguous report aliases should only block document matching.
                    if not row['enabled']:
                        raise
                    prefix_conflict = True
                    continue
                if not name:
                    continue
                if not row['enabled']:
                    disabled_ids.setdefault(name, []).append(cid)
                if cid in prefixes and name not in prefixes:
                    overrides.setdefault(name, []).extend(prefixes[cid])
        return {
            'companies': [
                {'company_id': c['name'], 'display_name': c['name'],
                 'securities': c['securities'], 'enabled': c['enabled']}
                for c in scope['companies']
            ],
            'registry_version': scope['registry_sha256'],
            'config_version': scope['config_sha256'],
            'unmatched_count': len(scope['unmatched']),
            'disabled_ids': disabled_ids, 'prefixes': overrides,
            'prefix_conflict': prefix_conflict,
        }
    except FileNotFoundError:
        raise ValueError('未找到公司登记或名单文件已变化，请核对后刷新。') from None
    except (ValueError, OSError, TypeError, KeyError):
        # Parser exceptions may contain values from a private register.
        raise ValueError('无法核定公司范围，请核对公司登记、停用设置及旧名单的身份匹配。') from None
