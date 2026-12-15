"""Contract checks for the service without touching the user's live Reminders."""
from copy import deepcopy
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from unittest.mock import Mock

from .backend import ConnectorError
from .server import Connector

LIST = 'AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA'
READ_ONLY = 'BBBBBBBB-BBBB-BBBB-BBBB-BBBBBBBBBBBB'


class MemoryStore:
    authorized = True

    def __init__(self):
        self.items = {}
        self.writes = 0
        self.fail_after_create = False
        self.layout = None
        self.calendars = [
            {'id': LIST, 'title': 'Test', 'source': 'icloud', 'sourceTitle': 'iCloud', 'writable': True},
            {'id': READ_ONLY, 'title': 'Shared', 'source': 'icloud', 'sourceTitle': 'iCloud', 'writable': False},
        ]

    def request(self, payload):
        op = payload['op']
        if op == 'status':
            return {'authorized': self.authorized}
        if not self.authorized:
            raise ConnectorError(403, 'unauthorized')
        if op == 'calendars':
            return {'calendars': self.calendars}
        if op == 'snapshot':
            selected = payload.get('calendarID')
            result = {'calendars': self.calendars, 'reminders': [
                deepcopy(row) for row in self.items.values() if not selected or row['calendarId'] == selected
            ]}
            if payload.get('includeLayout') and self.layout:
                result['layout'] = self.layout
            return result
        item_id = payload.get('id')
        if op == 'remove-checked':
            item = self.items.get(item_id)
            if item is None:
                raise ConnectorError(404, 'missing')
            if (item['readOnly'] or item['recurring'] or item['calendarId'] != payload['calendarID']
                    or any(item[k] != v for k, v in payload['identity'].items())
                    or any(item['fields'][k] != v for k, v in payload['expected'].items())):
                raise ConnectorError(409, 'changed')
            del self.items[item_id]
            return {'id': item_id, 'deleted': True}
        if item_id:
            item = self.items[item_id]
            if item['readOnly']:
                raise ConnectorError(409, 'read only')
            if any(item['fields'][key] != value for key, value in payload['expected'].items()):
                raise ConnectorError(409, 'changed')
            item['fields'].update(payload['fields'])
        else:
            for item in self.items.values():
                if payload.get('createMarker') is not None and item['marker'] == payload['createMarker']:
                    return deepcopy(item)
            if payload['calendarID'] == READ_ONLY:
                raise ConnectorError(409, 'read only')
            item = {
                'id': str(uuid.uuid4()).upper(), 'calendarId': payload['calendarID'], 'readOnly': False,
                'externalId': 'cloud', 'recurring': False, 'marker': payload.get('createMarker'), 'url': None,
                'fields': {'title': '', 'notes': '', 'completed': False, 'due': None, 'priority': 0,
                           'column': 'todo', 'parentId': None, **payload['fields']},
            }
            self.items[item['id']] = item
        self.writes += 1
        if not item_id and self.fail_after_create:
            self.fail_after_create = False
            raise ConnectorError(503, 'response uncertain')
        return deepcopy(item)


class Metadata:
    def read(self):
        return {'accounts': [{'groups': [{'id': 'p', 'name': 'Project'}],
                              'lists': [{'id': LIST.lower(), 'name': 'Old', 'parent_group_id': 'p',
                                         'sections': [], 'items': []}],
                              'name': 'iCloud'}], 'section_membership_fresh': True}


class ConnectorFixture:
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.native = MemoryStore()
        self.path = Path(self.directory.name) / 'creates.sqlite'
        self.start()

    def start(self):
        self.server = Connector(0, 'test-token', self.native, Metadata(), self.path)
        self.worker = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})
        self.worker.start()

    def stop(self):
        self.server.shutdown()
        self.worker.join()
        self.server.server_close()

    def tearDown(self):
        self.stop()

    def request(self, path, payload=None, method=None, token='test-token'):
        connection = HTTPConnection('127.0.0.1', self.server.server_port, timeout=2)
        try:
            connection.request(method or ('GET' if payload is None else 'POST'), '/api/reminders/' + path,
                               None if payload is None else json.dumps(payload),
                               {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
            result = connection.getresponse()
            return result.status, json.load(result)
        finally:
            connection.close()


class ConnectorTests(ConnectorFixture, unittest.TestCase):
    def test_section_pruning_requires_fresh_membership_and_includes_completed_items(self):
        section = str(uuid.uuid4())
        item = {'id': str(uuid.uuid4()), 'section_id': section, 'completed': True}
        calendar = {'id': LIST, 'sections': [{'id': section}], 'items': [item], 'writable': True}
        tree = {'accounts': [{'lists': [calendar]}], 'section_membership_fresh': False}
        self.server.tree = Mock(return_value=tree)
        self.server.hierarchy.call = Mock()
        self.server.native.request = Mock(return_value={'removedSection': section})
        request = {'op': 'pruneEmptySection', 'listId': LIST, 'sectionId': section}
        self.assertEqual(self.request('sync', request)[0], 409)
        tree['section_membership_fresh'] = True
        self.assertEqual(self.request('sync', request), (200, {'occupied': True}))
        self.server.hierarchy.call.assert_not_called()
        item['section_id'] = None
        self.server.hierarchy.call.return_value = {'memberships': {LIST.lower(): {item['id']: section}}}
        self.assertEqual(self.request('sync', request), (200, {'occupied': True}))
        self.server.native.request.assert_not_called()
        self.server.hierarchy.call.return_value = {'memberships': {LIST.lower(): {}}}
        self.assertEqual(self.request('sync', request), (200, {'removedSection': section}))
        self.server.native.request.assert_called_once_with({'op': 'prune-empty-section',
            'calendarID': LIST, 'sectionID': section, 'itemIDs': [item['id']]})

    def test_two_clients_share_the_object_and_field_preflight(self):
        code, first = self.request('items', {'title': 'Initial', 'list_id': LIST})
        self.assertEqual(code, 200)
        bindings = {'calendarId': LIST}
        code, snapshot = self.request('sync', {'op': 'snapshot', 'bindings': bindings})
        self.assertEqual(code, 200)
        prior = snapshot['reminders'][0]
        self.assertEqual(prior['id'], first['id'])
        intent = {'taskId': 'test', 'action': 'update', 'expected': prior,
                  'desired': {**prior['fields'], 'title': 'Changed from Palboo'}}
        self.assertEqual(self.request('sync', {'op': 'write', 'bindings': bindings, 'intent': intent})[0], 200)
        self.assertEqual(self.request('items/' + prior['id'], {'completed': True, 'expected': {'completed': False}},
                                      'PATCH')[0], 200)
        self.assertEqual(self.request('sync', {'op': 'write', 'bindings': bindings, 'intent': intent})[0], 409)
        _, tree = self.request('tree')
        item = tree['accounts'][0]['lists'][0]['items'][0]
        self.assertTrue(item['completed'])
        self.assertEqual(item['title'], 'Changed from Palboo')
        self.assertEqual(self.native.writes, 3)

    def test_checked_removal_requires_exact_current_identity_and_fields(self):
        bindings = {'calendarId': LIST}
        _, one = self.request('items', {'title': 'Delete this', 'list_id': LIST})
        _, other = self.request('items', {'title': 'Keep this', 'list_id': LIST})
        _, snapshot = self.request('sync', {'op': 'snapshot', 'bindings': bindings})
        prior = next(row for row in snapshot['reminders'] if row['id'] == one['id'])
        intent = {'taskId': 'test', 'action': 'deleteBoth', 'expected': prior, 'desired': prior['fields']}
        request = {'op': 'write', 'bindings': {'calendarId': READ_ONLY}, 'intent': intent}
        self.assertEqual(self.request('sync', request)[0], 409)
        request['bindings'] = bindings
        self.native.items[one['id']]['fields']['notes'] = 'Concurrent change'
        self.assertEqual(self.request('sync', request)[0], 409)
        self.assertIn(one['id'], self.native.items)
        self.native.items[one['id']]['fields']['notes'] = prior['fields']['notes']
        self.native.items[one['id']]['externalId'] = 'different'
        self.assertEqual(self.request('sync', request)[0], 409)
        self.native.items[one['id']]['externalId'] = prior['externalId']
        self.assertEqual(self.request('sync', request), (200, {'id': one['id'], 'deleted': True}))
        self.assertEqual(self.request('sync', request)[0], 404)
        self.assertEqual(list(self.native.items), [other['id']])

    def test_lost_response_does_not_duplicate_either_clients_create(self):
        self.native.fail_after_create = True
        request_id = str(uuid.uuid4())
        payload = {'title': 'Volair', 'list_id': LIST, 'request_id': request_id}
        self.assertEqual(self.request('items', payload)[0], 503)
        self.stop()
        self.start()
        self.assertEqual(self.request('items', payload)[0], 409)
        self.native.fail_after_create = True
        pending = {'op': 'write', 'bindings': {'calendarId': LIST}, 'intent': {
            'taskId': str(uuid.uuid4()), 'action': 'create', 'expected': None,
            'desired': {'title': 'Palboo', 'notes': '', 'completed': False},
        }}
        self.assertEqual(self.request('sync', pending)[0], 503)
        self.stop()
        self.start()
        self.assertEqual(self.request('sync', pending)[0], 200)
        self.assertEqual(len(self.native.items), 2)

    def test_authorization_and_read_only_scope(self):
        self.assertEqual(self.request('items', {'title': 'Read only', 'list_id': READ_ONLY})[0], 409)
        self.assertEqual(self.request('tree', token='other')[0], 401)
        self.native.authorized = False
        self.assertEqual(self.request('tree')[0], 403)
        self.assertEqual(len(self.native.items), 0)

    def test_tree_uses_live_order_and_does_not_claim_cached_membership_is_current(self):
        first = self.request('items', {'title': 'First created', 'list_id': LIST})[1]['id']
        second = self.request('items', {'title': 'Second created', 'list_id': LIST})[1]['id']
        third = self.request('items', {'title': 'Unranked', 'list_id': LIST})[1]['id']
        self.native.layout = {'accounts': [{
            'name': 'iCloud',
            'groups': [{'id': 'p', 'name': 'Project'}],
            'lists': [{
                'id': LIST.lower(), 'name': 'Live name', 'parent_group_id': 'p',
                'sections': [{'id': 's', 'name': 'Current section'}],
                'item_order': ['no-longer-in-list', second.lower(), first.lower()],
            }],
        }]}
        self.server.hierarchy.read = lambda: {
            'accounts': Metadata().read()['accounts'],
            'section_memberships': {second.lower(): 's', first.lower(): 'obsolete-section'},
            'section_membership_fresh': False,
        }
        code, tree = self.request('tree?group=Project')
        self.assertEqual(code, 200)
        self.assertFalse(tree['section_membership_fresh'])
        node = tree['accounts'][0]['lists'][0]
        self.assertEqual(node['name'], 'Live name')
        self.assertEqual(node['sections'], [{'id': 's', 'name': 'Current section'}])
        self.assertEqual([item['id'] for item in node['items']], [second, first, third])
        self.assertEqual([item['section_id'] for item in node['items']], ['s', None, None])

    def test_empty_group_candidates_require_native_layout_and_count_all_children(self):
        self.assertNotIn('empty_group_ids', self.request('tree')[1])
        self.native.layout = {'accounts': [{
            'name': 'iCloud',
            'groups': [
                {'id': 'empty', 'name': 'Empty', 'parent_group_id': None},
                {'id': 'parent', 'name': 'Parent', 'parent_group_id': None},
                {'id': 'nested', 'name': 'Nested', 'parent_group_id': 'parent'},
                {'id': 'hidden-list', 'name': 'Has an unprojected list', 'parent_group_id': None},
            ],
            'lists': [{'id': 'unavailable-list', 'parent_group_id': 'hidden-list'}],
        }]}
        code, tree = self.request('tree')
        self.assertEqual(code, 200)
        self.assertEqual(tree['empty_group_ids'], ['empty', 'nested'])
        self.assertNotIn('empty_group_ids', self.request('tree?group=Empty')[1])


class NativeTaskTests(ConnectorFixture, unittest.TestCase):
    def test_native_route_requires_auth_and_cannot_dispatch_store_commands(self):
        metadata = {'action': 'read', 'listIds': [LIST]}
        self.assertEqual(self.request('native', metadata, token='bad')[0], 401)
        self.assertEqual(self.request('native', {'action': 'remove'})[0], 400)
        fake = Mock(return_value={'lists': {LIST.lower(): {'order': []}}})
        self.server.native.request = fake
        self.assertEqual(self.request('native', metadata)[0], 200)
        fake.assert_called_once_with({'op': 'native-items', 'input': metadata})

    def test_each_native_error_leaves_normal_tree_and_writes_available(self):
        real = self.native.request
        def dispatch(payload):
            if payload['op'] == 'native-items':
                raise ConnectorError(409, 'changed')
            return real(payload)
        self.native.request = dispatch
        for action in ('parent', 'move', 'removeImage', 'addImage', 'image', 'read'):
            with self.subTest(action=action):
                self.assertEqual(self.request('native', {'action': action})[0], 409)
                status, item = self.request('items', {'title': action, 'list_id': LIST, 'request_id': str(uuid.uuid4())})
                self.assertEqual(status, 200)
                self.assertEqual(self.request('items/' + item['id'], {'notes': 'safe'}, method='PATCH')[0], 200)
                self.assertEqual(self.request('tree')[0], 200)


if __name__ == '__main__':
    unittest.main()
