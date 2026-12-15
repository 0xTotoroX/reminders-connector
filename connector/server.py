"""[INPUT] Private loopback requests, a signed EventKit app, and local discovery files.
[OUTPUT] Shared read/write HTTP API for the Volair and Palboo clients.
[POS] Independent per-user background process; no Dashboard or browser dependency.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
from __future__ import annotations

import argparse
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from urllib.parse import parse_qs, unquote, urlsplit
import uuid

from .backend import (
    ConnectorError, EventKit, Hierarchy, SUPPORT, board_request, field_dict,
    project_tree, public_item, require_id, write_private,
)
from .hierarchy_edits import edit_hierarchy, prune_empty_group

CONNECTOR_ID = 'reminders-connector'
CONNECTOR_VERSION = '1.4.0'
CONNECTOR_BUILD = 18
PROTOCOL_VERSION = 1
HOST = '127.0.0.1'
PORT = 41937
DATA = SUPPORT / 'service'


class Connector(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port, token, native, hierarchy, database):
        super().__init__((HOST, port), Handler)
        self.token = token
        self.native = native
        self.hierarchy = hierarchy
        # The same lock covers all read-modify-write requests, including clients
        # on both endpoints and CLI calls. EventKit rechecks the actual object.
        self.serial = threading.RLock()
        self.database = database
        with sqlite3.connect(database) as db:
            db.execute('CREATE TABLE IF NOT EXISTS creates (id TEXT PRIMARY KEY, request TEXT NOT NULL, result TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS hierarchy_creates '
                       '(id TEXT PRIMARY KEY, request TEXT NOT NULL, object_id TEXT NOT NULL, result TEXT, source TEXT NOT NULL, group_id TEXT)')
        os.chmod(database, 0o600)

    def tree(self, include_completed, group):
        snapshot = self.native.request({'op': 'snapshot', 'includeLayout': True})
        return project_tree(snapshot, self.hierarchy.read(), include_completed, group)

    def create(self, payload):
        request = {'op': 'write', 'calendarID': require_id(payload.get('list_id')),
                   'fields': {key: payload[key] for key in ['title', 'notes', 'url', 'due', 'priority'] if key in payload}}
        request_id = payload.get('request_id')
        if not request_id:
            # Existing Volair clients can write through the same service.
            return public_item(self.native.request(request))
        idempotency_key = str(uuid.UUID(request_id))
        signature = json.dumps(request, sort_keys=True)
        with sqlite3.connect(self.database) as db:
            prior = db.execute('SELECT request, result FROM creates WHERE id = ?', (idempotency_key,)).fetchone()
            if prior:
                if prior[0] != signature:
                    raise ConnectorError(409, '这次创建标识已用于其他事项')
                if prior[1] is None:
                    raise ConnectorError(409, '上次创建结果未确认，先核对提醒事项清单')
                return json.loads(prior[1])
            db.execute('INSERT INTO creates (id, request) VALUES (?, ?)', (idempotency_key, signature))
            db.commit()
            try:
                item = public_item(self.native.request(request))
            except ConnectorError as error:
                if error.status < 500:
                    db.execute('DELETE FROM creates WHERE id = ?', (idempotency_key,))
                    db.commit()
                raise
            db.execute('UPDATE creates SET result = ? WHERE id = ?', (json.dumps(item), idempotency_key))
            return item


class Handler(BaseHTTPRequestHandler):
    # Requests can carry user data or tokens. Only the client gets the result.
    def log_message(self, *_):
        pass

    def send(self, code, value):
        data = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def body(self, maximum=1_048_576):
        size = int(self.headers.get('Content-Length', 0))
        if not 0 < size <= maximum:
            raise ConnectorError(400, '请求内容为空或太大')
        return field_dict(json.loads(self.rfile.read(size)))

    def route(self):
        target = urlsplit(self.path)
        path, query = target.path, parse_qs(target.query)
        # No web origin participates in the reminder service or authorization.
        host = self.headers.get('Host')
        if self.headers.get('Origin') or host not in {f'{HOST}:{self.server.server_port}',
                                                      f'localhost:{self.server.server_port}'}:
            raise ConnectorError(403, '提醒事项连接器只接受本机客户端')
        if self.command == 'GET' and path == '/api/health':
            status = self.server.native.request({'op': 'status'})
            return {
                'ok': True, 'service': CONNECTOR_ID, 'protocolVersion': PROTOCOL_VERSION,
                'connectorVersion': CONNECTOR_VERSION,
                'connectorBuild': CONNECTOR_BUILD, 'remindersAuthorized': status['authorized'],
            }
        token = self.headers.get('Authorization', '')
        if not hmac.compare_digest(token.encode(), ('Bearer ' + self.server.token).encode()):
            raise ConnectorError(401, '提醒事项连接器凭据无效')
        if self.command == 'GET' and path == '/api/reminders/tree':
            return self.server.tree(query.get('include_completed', ['true'])[0] != 'false',
                                    query.get('group', [None])[0])
        if self.command == 'POST' and path == '/api/reminders/native':
            body = self.body(12 * 1024 * 1024)
            action = body.get('action')
            if action not in ('read', 'image', 'addImage', 'removeImage', 'parent', 'move'):
                raise ConnectorError(400, '未知的原生事项操作')
            payload = {'op': 'native-items', 'input': body}
            if action in ('read', 'image'):
                return self.server.native.request(payload)
            with self.server.serial:
                return self.server.native.request(payload)
        with self.server.serial:
            if self.command == 'POST' and path == '/api/reminders/sync':
                body = self.body()
                if body.get('op') == 'editHierarchy':
                    return edit_hierarchy(self.server, body)
                if body.get('op') == 'verifiedDeletions':
                    requested = body.get('pairs', [])
                    if not isinstance(requested, list) or any(not isinstance(pair, list) or len(pair) != 2
                                                              or not all(isinstance(i, str) for i in pair)
                                                              for pair in requested):
                        raise ConnectorError(400, '事项身份无效')
                    proven = set(map(tuple, self.server.hierarchy.call('deleted-ids')['pairs']))
                    return {'pairs': [pair for pair in requested if tuple(pair) in proven]}
                if body.get('op') == 'pruneEmptySection':
                    return self.prune_empty_section(body)
                if body.get('op') == 'pruneEmptyGroup':
                    return prune_empty_group(self.server, body)
                return board_request(self.server.native, body)
            if self.command == 'POST' and path == '/api/reminders/items':
                return self.server.create(self.body())
            if self.command == 'POST' and path == '/api/reminders/organize':
                return self.organize(self.body())
            if (match := re.fullmatch(r'/api/reminders/items/([^/]+)', path)):
                item_id = require_id(unquote(match[1]))
                if self.command == 'DELETE':
                    return self.server.native.request({'op': 'remove', 'id': item_id})
                if self.command == 'PATCH':
                    body = self.body()
                    fields = {key: body[key] for key in ('title', 'notes', 'url', 'due', 'priority', 'completed')
                              if key in body}
                    expected = field_dict(body.get('expected', {}))
                    return public_item(self.server.native.request({
                        'op': 'write', 'id': item_id, 'fields': fields, 'expected': expected,
                        'moveTo': body.get('list_id'),
                    }))
        raise ConnectorError(404, '未知的提醒事项入口')

    def prune_empty_section(self, body):
        list_id = require_id(body.get('listId')).lower()
        section_id = require_id(body.get('sectionId')).lower()
        tree = self.server.tree(True, None)
        if not tree.get('section_membership_fresh'):
            raise ConnectorError(409, '分区归属尚未实时确认')
        for account in tree['accounts']:
            for calendar in account['lists']:
                if calendar['id'].lower() != list_id:
                    continue
                if not any(s['id'].lower() == section_id for s in calendar['sections']):
                    return {'absent': True}
                if any((item.get('section_id') or '').lower() == section_id for item in calendar['items']):
                    return {'occupied': True}
                # Re-read membership just before saving, including completed and nested reminders.
                membership = self.server.hierarchy.call('live-memberships')['memberships'].get(list_id, {})
                ids = [item['id'].lower() for item in calendar['items']]
                if any(membership.get(item) == section_id for item in ids):
                    return {'occupied': True}
                return self.server.native.request({'op': 'prune-empty-section',
                    'calendarID': calendar['id'], 'sectionID': section_id, 'itemIDs': ids})
        raise ConnectorError(409, '原列表暂不可用')

    def organize(self, body):
        operation = body.get('operation')
        values = body.get('arguments')
        if not isinstance(values, list) or not all(isinstance(arg, str) for arg in values):
            raise ConnectorError(400, '层级参数无效')
        if operation == 'list-create':
            if len(values) not in {1, 2}:
                raise ConnectorError(400, '请选择列表名称和可选分组')
            calendars = self.server.native.request({'op': 'calendars'})['calendars']
            sources = {row['source'] for row in calendars if row['writable'] and row['sourceTitle'] == 'iCloud'}
            if len(sources) != 1:
                raise ConnectorError(409, '无法确定唯一可写的 iCloud 账户')
            created = self.server.native.request({'op': 'list-create', 'source': sources.pop(), 'title': values[0]})
            if len(values) == 2:
                self.server.hierarchy.call('list-group', created['id'], '--group', values[1])
            return created
        if operation not in {'group-create', 'group-rename', 'list-group', 'section-create', 'section-rename',
                             'item-section'}:
            raise ConnectorError(400, '未知层级操作')
        return self.server.hierarchy.call(operation, *values)

    def execute(self):
        try:
            self.send(200, self.route())
        except ConnectorError as error:
            self.send(error.status, {'ok': False, 'error': str(error)})
        except (ValueError, TypeError, KeyError):
            self.send(400, {'ok': False, 'error': '请求字段无效'})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, RuntimeError, sqlite3.Error):
            self.send(503, {'ok': False, 'error': '连接器暂未完成请求，请先检查提醒事项'})

    do_GET = do_POST = do_PATCH = do_DELETE = execute


def serve(app, directory=DATA, port=PORT):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(directory / 'service.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        token_file = directory / 'token'
        if token_file.exists():
            token = token_file.read_text().strip()
            if not re.fullmatch(r'[0-9a-fA-F]{32,128}', token):
                raise ValueError('已有提醒事项凭据无效')
        else:
            token = secrets.token_hex(32)
            write_private(token_file, (token + '\n').encode())
        with Connector(port, token, EventKit(app), Hierarchy(), directory / 'creates.sqlite') as service:
            address = service.server_address[1]
            contents = json.dumps({
                'url': f'http://{HOST}:{address}', 'port': address, 'token': token, 'pid': os.getpid(),
            }).encode()
            write_private(directory / 'runtime.json', contents)
            write_private(directory / 'connection.json', contents)
            service.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', type=Path, required=True)
    parser.add_argument('--data', type=Path, default=DATA)
    parser.add_argument('--port', type=int, default=PORT)
    args = parser.parse_args()
    serve(args.app, args.data, args.port)


if __name__ == '__main__':
    main()
