"""Shared identities for admission checks; never infer approval or classification."""
import hashlib
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_contract(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


RAW = load_contract('_admission_raw', HERE / 'research-data/v0.2.0/validate.py')
load_json = RAW.load_json
loads_json = RAW.loads_json


def digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(',', ':'), allow_nan=False).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def raw_digest(packet, record):
    return digest({'subject': packet['subject'], 'source': packet['source'], 'record': record})


def raw_collection_digest(packets):
    # Packet enumeration order is not a financial fact. Bind all packet fields,
    # including empty packets; the publication also binds actual file bytes.
    return digest(sorted(packets, key=lambda p: (p['subject']['id'], p['source']['id'])))


def raw_source_digest(packet):
    return digest({'subject': packet['subject'], 'source': packet['source']})
