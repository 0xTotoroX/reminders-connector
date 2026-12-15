"""[INPUT] Native EventKit responses and optional Apple Reminders hierarchy data.
[OUTPUT] Shared listing, write and hierarchy contracts for Volair, Palboo and rem.
[POS] Service business rules; no network or GUI setup.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from datetime import datetime
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from zoneinfo import ZoneInfo

SUPPORT = Path.home() / 'Library/Application Support/RemindersConnector'
DISCOVERY = SUPPORT / 'runtime.json'
WORKER_TIMEOUT = 38
SHARED_FIELDS = ('title', 'notes', 'completed')
ROOT = Path(__file__).resolve().parent


class ConnectorError(RuntimeError):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def write_private(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(contents)
            handle.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class EventKit:
    def __init__(self, app):
        self.app = Path(app).resolve()
        self.lock = threading.RLock()

    def request(self, payload):
        # Authorization status is an OS read with its own worker. Keep health checks
        # responsive while a snapshot or write holds the EventKit queue.
        separate = payload.get('op') == 'native-items' and payload['input'].get('action') in ('read', 'image')
        guard = nullcontext() if payload.get('op') == 'status' or separate else self.lock
        with guard, tempfile.TemporaryDirectory(prefix='volair-reminders-') as scratch:
            path = Path(scratch)
            request = path / 'request'
            result = path / 'result'
            write_private(request, json.dumps(payload).encode())
            write_private(result, b'')
            command = [
                '/usr/bin/open', '-n', '-a', str(self.app), '-i', str(request), '-o', str(result),
            ]
            if payload.get('op') != 'authorize':
                command.append('-g')
            command.extend(['--args', '--store'])
            timeout = 125 if payload.get('op') == 'authorize' else (8 if payload.get('op') == 'native-items' else WORKER_TIMEOUT)
            try:
                subprocess.run(command, check=True, timeout=8, capture_output=True)
            except (OSError, subprocess.SubprocessError) as error:
                raise ConnectorError(503, '无法打开提醒事项连接器助手') from error
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                data = result.read_bytes()
                if data.endswith(b'\n'):
                    value = json.loads(data)
                    if value.get('ok'):
                        return value['data']
                    raise ConnectorError(value.get('status', 503), value.get('error', '提醒事项操作失败'))
                time.sleep(0.04)
            raise ConnectorError(503, '提醒事项请求结果未确认，请重新读取')


class Hierarchy:
    def __init__(self, script=ROOT / 'hierarchy/apple_reminders_edit.py'):
        self.script = script

    def read(self):
        # Recurring tasks, IDs and all writes still come from EventKit. Only
        # metadata not exposed by the public framework comes from this adapter.
        native = None
        try:
            native = self.call('native-tree', '--include-items', timeout=9)
        except ConnectorError:
            pass
        if native is not None and native.get('section_membership_fresh', True):
            return native
        # The native helper may see the lists but lack permission to read
        # section membership. Prefer live metadata if the service can read it.
        try:
            return self.call('tree', '--include-items', timeout=7)
        except ConnectorError:
            return native or {'accounts': [], 'section_membership_fresh': False}

    def call(self, *parts, timeout=20):
        import sys
        try:
            process = subprocess.run(
                [sys.executable, '-E', '-s', '-B', str(self.script), '--route', 'app', *parts],
                check=True, timeout=timeout, capture_output=True,
            )
            return json.loads(process.stdout)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ConnectorError(503, '系统暂未提供群组或分区，请检查层级助手的权限') from error


def require_id(value):
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise ConnectorError(400, '事项或列表标识无效')
    return value


def field_dict(value):
    if not isinstance(value, dict):
        raise ConnectorError(400, '提醒事项字段格式无效')
    return value


def scope_snapshot(native, bindings):
    target = require_id(bindings.get('calendarId'))
    all_lists = bindings.get('allLists') is True
    result = native.request({'op': 'snapshot', 'calendarID': None if all_lists else target})
    calendars = result['calendars']
    if (all_lists and not calendars) or (
        not all_lists and not any(row['id'] == target and row['writable'] for row in calendars)
    ):
        raise ConnectorError(409, '同步范围已不可用，请重新选择列表')
    for item in result['reminders']:
        # Palboo's Remote also uses deny_unknown_fields inside Fields; all of
        # its shared business fields retain the same JSON and EventKit IDs.
        item.pop('url', None)
    return result


def board_request(native, payload):
    operation = payload.get('op')
    if operation in {'status', 'calendars'}:
        return native.request({'op': operation})
    if operation == 'createLists':
        source = require_id(payload.get('source'))
        result = native.request({'op': 'calendars'})
        existing = [item for item in result['calendars']
                    if item['source'] == source and item['title'].casefold() == 'palboo']
        if len(existing) > 1:
            raise ConnectorError(409, '同名列表不唯一，请手动选择')
        if existing:
            if not existing[0]['writable']:
                raise ConnectorError(409, '同名列表不可写')
            return {**result, 'bindings': {'calendarId': existing[0]['id']}}
        item = native.request({'op': 'list-create', 'source': source, 'title': 'Palboo'})
        return {**native.request({'op': 'calendars'}), 'bindings': {'calendarId': item['id']}}
    bindings = field_dict(payload.get('bindings'))
    if operation == 'snapshot':
        return scope_snapshot(native, bindings)
    if operation != 'write':
        raise ConnectorError(400, '未识别的同步请求')
    default = require_id(bindings.get('calendarId'))
    all_lists = bindings.get('allLists') is True
    intent = field_dict(payload.get('intent'))
    desired = field_dict(intent.get('desired'))
    action, expected = intent.get('action'), intent.get('expected')
    if action == 'create' and expected is None:
        import re
        task = require_id(intent.get('taskId'))
        if not re.fullmatch(r'[A-Za-z0-9_-]+', task):
            raise ConnectorError(400, '新建任务标识无效')
        target = require_id(desired.get('calendarId', default))
        if not all_lists and target != default:
            raise ConnectorError(409, '新建目标不在同步范围内')
        request = {
            'op': 'write', 'calendarID': target, 'createMarker': f'palboo://task/{task}',
            'fields': {key: desired[key] for key in SHARED_FIELDS},
        }
    elif action == 'update' and isinstance(expected, dict):
        target = require_id(expected.get('calendarId', default))
        if (not all_lists and target != default) or expected.get('readOnly') or expected.get('recurring'):
            raise ConnectorError(409, '远端事项只读或不在同步范围内')
        baseline = field_dict(expected.get('fields'))
        changed = {key: desired[key] for key in SHARED_FIELDS if desired[key] != baseline[key]}
        if not changed:
            raise ConnectorError(400, '没有待写入字段')
        request = {
            'op': 'write', 'id': require_id(expected['id']), 'calendarID': target, 'fields': changed,
            'expected': {key: baseline[key] for key in SHARED_FIELDS}, 'strict': True,
            'identity': {key: expected.get(key) for key in ('externalId', 'marker')},
        }
    elif action == 'deleteBoth' and isinstance(expected, dict):
        target = require_id(expected.get('calendarId') or default)
        if (not all_lists and target != default) or expected.get('readOnly') or expected.get('recurring'):
            raise ConnectorError(409, '远端事项只读或不在同步范围内')
        baseline = field_dict(expected.get('fields'))
        return native.request({
            'op': 'remove-checked', 'id': require_id(expected.get('id')), 'calendarID': target,
            'expected': {key: baseline[key] for key in SHARED_FIELDS},
            'strict': True, 'identity': {key: expected.get(key) for key in ('externalId', 'marker')},
        })
    else:
        raise ConnectorError(400, '写入操作与远端身份不一致')
    remote = native.request(request)
    remote.pop('url', None)
    return {'remote': remote}


def public_item(record, section=None):
    fields = record['fields']
    due = fields.get('due')
    iso = None
    if due:
        zone = ZoneInfo(due['timeZone']) if due.get('timeZone') else None
        date = datetime(due['year'], due['month'], due['day'], due.get('hour', 0), due.get('minute', 0), tzinfo=zone)
        iso = date.date().isoformat() if 'hour' not in due else date.isoformat()
    return {
        'id': record['id'], 'list_id': record['calendarId'], 'section_id': section,
        'title': fields['title'], 'notes': fields['notes'], 'completed': fields['completed'],
        'url': record.get('url'), 'priority': fields.get('priority', 0), 'due': iso,
        'all_day': bool(due and 'hour' not in due), 'time_zone': due.get('timeZone') if due else None,
    }


def project_tree(snapshot, hierarchy, include_completed=True, group=None):
    calendars = {row['id'].casefold(): row for row in snapshot['calendars']}
    by_list = defaultdict(list)
    for row in snapshot['reminders']:
        if include_completed or not row['fields']['completed']:
            by_list[row['calendarId'].casefold()].append(row)
    metadata = hierarchy['accounts']
    prior_lists = {source['id'].casefold(): source for account in metadata for source in account['lists']}
    cached_memberships = hierarchy.get('section_memberships', {})
    memberships_fresh = hierarchy.get('section_membership_fresh', True)
    native_layout = snapshot.get('layout', {}).get('accounts')
    layout = native_layout or metadata
    accounts = []
    for original in layout:
        groups = original['groups']
        group_ids = {g['id'] for g in groups if not group or g['name'].casefold() == group.casefold()}
        lists = []
        for source in original['lists']:
            key = source['id'].casefold()
            calendar = calendars.pop(key, None)
            if not calendar or (group and source.get('parent_group_id') not in group_ids):
                continue
            remaining = {row['id'].casefold(): row for row in by_list[key]}
            items = []
            sections = {entry['id'] for entry in source.get('sections', [])}
            prior = prior_lists.get(key, {})
            if sections and 'items' not in prior:
                memberships_fresh = False
            memberships = {member['id'].casefold(): member.get('section_id') for member in prior.get('items', [])}
            layout_order = [identifier.casefold() for identifier in source.get('item_order', [])]
            for identifier in dict.fromkeys([*layout_order, *memberships, *remaining]):
                if identifier in remaining:
                    section = memberships.get(identifier, cached_memberships.get(identifier))
                    items.append(public_item(remaining[identifier], section if section in sections else None))
            node = {name: value for name, value in source.items() if name != 'item_order'}
            lists.append({**node, 'id': calendar['id'], 'writable': calendar['writable'], 'items': items})
        accounts.append({'name': original['name'], 'groups': groups, 'lists': lists})
    if not group:
        unmatched = {}
        for key, calendar in calendars.items():
            account = unmatched.setdefault(calendar['source'], {
                'name': calendar['sourceTitle'], 'groups': [], 'lists': [],
            })
            account['lists'].append({
                'id': calendar['id'], 'name': calendar['title'], 'writable': calendar['writable'],
                'parent_group_id': None, 'sections': [], 'items': [public_item(row) for row in by_list[key]],
            })
        accounts.extend(unmatched.values())
    result = {'schema_version': 2, 'accounts': accounts,
              'section_membership_fresh': memberships_fresh and not calendars}
    if native_layout and not group:
        # The EventKit projection may omit lists that are still present in the native directory.
        occupied = {node['parent_group_id'] for account in native_layout
                    for collection in ('groups', 'lists') for node in account[collection]}
        result['empty_group_ids'] = [node['id'] for account in native_layout
                                     for node in account['groups'] if node['id'] not in occupied]
    return result
