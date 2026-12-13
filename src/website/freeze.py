"""Trusted installation snapshot of the Web role's runtime dependencies."""
from importlib import metadata
import json
from pathlib import Path
import shutil

from packaging.markers import default_environment
from packaging.requirements import Requirement


def freeze_web_dependencies(destination):
    destination = Path(destination)
    destination.mkdir()
    pending = [(name, frozenset()) for name in ('fastapi', 'uvicorn', 'jinja2', 'markdown-it-py', 'bleach', 'websockets')]
    pending.append(('jsonschema', frozenset(['format-nongpl'])))
    processed, copied, versions = set(), set(), {}
    while pending:
        name, extras = pending.pop()
        distribution = metadata.distribution(name)
        key = distribution.metadata['Name'].lower().replace('_', '-')
        if (key, extras) in processed:
            continue
        processed.add((key, extras))
        versions[key] = distribution.version
        environments = [{**default_environment(), 'extra': extra} for extra in extras | {''}]
        for value in distribution.requires or []:
            requirement = Requirement(value)
            if not requirement.marker or any(requirement.marker.evaluate(env) for env in environments):
                pending.append((requirement.name, frozenset(requirement.extras)))
        for entry in distribution.files or []:
            # Distribution records also contain console scripts outside site-packages.
            if not entry.parts or any(part in ('.', '..') for part in entry.parts) or entry.suffix in ('.pyc', '.pth'):
                continue
            if entry in copied:
                continue
            source = Path(distribution.locate_file(entry))
            if not source.is_file():
                raise ValueError('Web 依赖文件缺失：' + str(entry))
            target = destination / entry
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            copied.add(entry)
    (destination / 'website-dependencies.json').write_text(json.dumps(versions, sort_keys=True, indent=2))
