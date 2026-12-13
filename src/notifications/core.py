"""One authoritative receipt, owned lock, conservative recovery; local POSIX FS."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from typing import Mapping

from schemas.file_transactions import locked, write_json
from .transport import Transport, TransportResult


class NotificationError(ValueError):
    """Safe diagnostic: never embeds recipient, message or transport output."""


_KEY = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,127}\Z')
_HASH = re.compile(r'[0-9a-f]{64}\Z')
_FINAL = {'submitted', 'unknown', 'not_sent'}
_REASONS = {'submitted': {'acknowledged'},
            'unknown': {'timeout', 'response_uncertain', 'transport_exception'},
            'not_sent': {'spawn_failed', 'interface_unavailable'}}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _require(condition: bool, code: str) -> None:
    if not condition:
        raise NotificationError(code)


def _key(value: str) -> None:
    _require(isinstance(value, str) and _KEY.fullmatch(value) is not None, 'invalid_notification_key')


def _timestamp(value) -> None:
    try:
        _require(isinstance(value, str) and datetime.fromisoformat(value).tzinfo is not None,
                 'invalid_receipt_timestamp')
    except (TypeError, ValueError):
        raise NotificationError('invalid_receipt_timestamp') from None


def _result_valid(result: TransportResult) -> bool:
    return (isinstance(result, TransportResult) and isinstance(result.status, str)
            and result.status in _FINAL and isinstance(result.reason, str)
            and result.reason in _REASONS[result.status]
            and (result.returncode is None or type(result.returncode) is int))


def _validate(record, key: str) -> dict:
    _require(isinstance(record, dict) and set(record) == {
        'version', 'identity', 'status', 'created_at', 'updated_at', 'attempts', 'delivery_confirmed'
    }, 'invalid_receipt_fields')
    _require(type(record['version']) is int and record['version'] == 1, 'unsupported_receipt_version')
    identity = record['identity']
    _require(isinstance(identity, dict) and set(identity) == {
        'key', 'transport', 'message_sha256', 'artifacts'}, 'invalid_receipt_identity')
    _require(identity['key'] == key, 'receipt_key_conflict')
    _key(identity['transport'])
    _require(isinstance(identity['message_sha256'], str)
             and _HASH.fullmatch(identity['message_sha256']) is not None, 'invalid_message_hash')
    artifacts = identity['artifacts']
    _require(isinstance(artifacts, list) and bool(artifacts), 'missing_artifact_identity')
    paths = []
    for item in artifacts:
        _require(isinstance(item, dict) and set(item) == {'path', 'sha256'}, 'invalid_artifact_identity')
        _require(isinstance(item['path'], str) and Path(item['path']).is_absolute()
                 and '\0' not in item['path'], 'invalid_artifact_path')
        _require(isinstance(item['sha256'], str) and _HASH.fullmatch(item['sha256']) is not None,
                 'invalid_artifact_hash')
        paths.append(item['path'])
    _require(paths == sorted(set(paths)), 'duplicate_or_unsorted_artifact_identity')
    for field in ('created_at', 'updated_at'):
        _timestamp(record[field])
    _require(record['delivery_confirmed'] is False, 'unsupported_delivery_confirmation')
    attempts = record['attempts']
    _require(isinstance(attempts, list) and len(attempts) <= 2, 'invalid_attempts')
    if not attempts:
        _require(record['status'] == 'blocked_missing_recipient', 'invalid_empty_attempt_status')
    for index, attempt in enumerate(attempts, 1):
        _require(isinstance(attempt, dict) and set(attempt) == {
            'number', 'started_at', 'finished_at', 'status', 'reason', 'returncode'}, 'invalid_attempt_fields')
        _require(type(attempt['number']) is int and attempt['number'] == index, 'invalid_attempt_number')
        _timestamp(attempt['started_at'])
        if attempt['status'] == 'sending':
            _require(attempt['finished_at'] is None and attempt['reason'] is None
                     and attempt['returncode'] is None, 'invalid_sending_attempt')
        else:
            _timestamp(attempt['finished_at'])
            result = TransportResult(attempt['status'], attempt['reason'], attempt['returncode'])
            _require(_result_valid(result), 'invalid_transport_result')
        if index < len(attempts):
            _require(attempt['status'] == 'not_sent', 'unsafe_retry_history')
    if attempts:
        _require(record['status'] == attempts[-1]['status'], 'receipt_attempt_status_mismatch')
    return record


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'duplicate_receipt_key')
        result[key] = value
    return result


def _read(path: Path, key: str) -> dict | None:
    if not path.exists():
        return None
    try:
        record = json.loads(path.read_bytes(), object_pairs_hook=_pairs,
                            parse_constant=lambda _: (_ for _ in ()).throw(NotificationError('invalid_json_constant')))
    except (OSError, ValueError, UnicodeError):
        raise NotificationError('unreadable_or_invalid_receipt') from None
    return _validate(record, key)


def _path(store: str | Path, key: str) -> Path:
    _key(key)
    return Path(store).resolve() / (key + '.json')


def read_receipt(store: str | Path, key: str) -> dict | None:
    """Read the authority for reconciliation. Does not send or touch business state."""
    with locked(_path(store, key)) as path:
        return _read(path, key)


def _identity(key, message, artifacts, transport):
    _key(key)
    _key(transport.name)
    _require(isinstance(message, str) and bool(message.strip()) and '\0' not in message
             and len(message.encode('utf-8')) <= 65536, 'invalid_message')
    _require(isinstance(artifacts, Mapping) and bool(artifacts), 'missing_artifacts')
    items = []
    for path, digest in artifacts.items():
        _require(isinstance(path, (str, Path)), 'invalid_artifact_path')
        _require(isinstance(digest, str) and _HASH.fullmatch(digest) is not None, 'invalid_artifact_hash')
        items.append({'path': str(Path(path).resolve()), 'sha256': digest})
    items.sort(key=lambda item: item['path'])
    _require(len({item['path'] for item in items}) == len(items), 'duplicate_artifact_identity')
    return {'key': key, 'transport': transport.name,
            'message_sha256': hashlib.sha256(message.encode('utf-8')).hexdigest(), 'artifacts': items}


def _check_artifacts(items):
    for item in items:
        try:
            with Path(item['path']).open('rb') as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
        except OSError:
            raise NotificationError('artifact_unavailable') from None
        _require(actual == item['sha256'], 'artifact_hash_mismatch')


def send_once(store: str | Path, key: str, *, message: str, recipient: str | None,
              artifacts: Mapping[str | Path, str], transport: Transport,
              authorized: bool = False, retry_not_sent: bool = False) -> dict:
    """Submit at most once unless a proven pre-send failure is explicitly retried once.

    Caller owns permission, stable key/store, already-reviewed result selection and
    message wording. Recipient is transient and MUST NOT be placed in key/paths.
    Existing sending/submitted/unknown receipts are returned without invoking transport.
    """
    _require(authorized is True, 'explicit_notification_authorization_required')
    _require(type(retry_not_sent) is bool, 'invalid_retry_flag')
    _require(recipient is None or isinstance(recipient, str), 'invalid_recipient')
    _require(not recipient or ('\0' not in recipient and '\n' not in recipient and '\r' not in recipient
                              and len(recipient) <= 512), 'invalid_recipient')
    identity = _identity(key, message, artifacts, transport)
    with locked(_path(store, key)) as path:
        record = _read(path, key)
        if record is not None:
            _require(record['identity'] == identity, 'notification_identity_conflict')
            if record['status'] in {'sending', 'submitted', 'unknown'}:
                return record
            if record['status'] == 'not_sent' and (not retry_not_sent or len(record['attempts']) >= 2):
                return record
        _check_artifacts(identity['artifacts'])
        at = _now()
        if record is None:
            record = {'version': 1, 'identity': identity, 'created_at': at, 'updated_at': at,
                      'status': 'blocked_missing_recipient', 'delivery_confirmed': False, 'attempts': []}
        if not recipient or not recipient.strip():
            # Preserve a prior not_sent attempt; missing recipient never resets history.
            record['updated_at'] = at
            write_json(path, _validate(record, key))
            return record
        attempt = {'number': len(record['attempts']) + 1, 'started_at': at, 'finished_at': None,
                   'status': 'sending', 'reason': None, 'returncode': None}
        record['attempts'].append(attempt)
        record.update(status='sending', updated_at=at)
        # Any persistence error here prevents transport invocation. A later crash
        # leaves sending and is conservatively blocked on the next call.
        write_json(path, _validate(record, key))
        try:
            result = transport.send(recipient, message)
            if not _result_valid(result):
                result = TransportResult('unknown', 'response_uncertain')
        except Exception:
            # Never persist exception messages: some transports include payloads.
            result = TransportResult('unknown', 'transport_exception')
        at = _now()
        attempt.update(status=result.status, reason=result.reason, returncode=result.returncode, finished_at=at)
        record.update(status=result.status, updated_at=at)
        write_json(path, _validate(record, key))
        return record
