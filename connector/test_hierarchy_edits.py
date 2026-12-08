"""Hierarchy HTTP contract tests. All Apple objects and membership reads are fixtures."""
from copy import deepcopy
from unittest import TestCase, mock
import uuid

from .backend import ConnectorError
from .test_service import ConnectorFixture, LIST, READ_ONLY

SECTION = str(uuid.uuid4())
GROUP = str(uuid.uuid4())
OTHER = str(uuid.uuid4()).upper()
EMPTY_GROUP = str(uuid.uuid4())
FOREIGN_GROUP = str(uuid.uuid4())


class HierarchyWorker:
    def __init__(self):
        self.lists = {
            LIST: self.node(LIST, 'Reference', 'account-a', GROUP),
            READ_ONLY: self.node(READ_ONLY, 'Read only', 'account-a', GROUP, writable=False),
            OTHER: self.node(OTHER, 'Other', 'account-b', None),
        }
        self.groups = {'account-a': {GROUP, EMPTY_GROUP}, 'account-b': {FOREIGN_GROUP}}
        self.names = {GROUP: 'Project', EMPTY_GROUP: 'Project', FOREIGN_GROUP: 'Project'}
        self.items = {}
        self.lose_response = False
        self.drop_write = False
        self.writes = []
        self.lists[LIST]['sections'] = [{'id': SECTION, 'name': 'Before'}]

    @staticmethod
    def node(i, name, source, group, writable=True):
        return dict(id=i, title=name, name=name, source=source, writable=writable,
                    parent_group_id=group, sections=[])

    def request(self, req):
        op = req['op']
        if op == 'hierarchy-layout':
            nodes = [deepcopy(n) for n in self.lists.values() if n['id'].lower() in req['listIDs']]
            group = req.get('groupId')
            for node in nodes:
                if group in self.groups[node['source']]:
                    node['selectedGroup'] = {'id': group, 'name': self.names[group]}
            return deepcopy({'calendars': nodes, 'lists': nodes})
        if op == 'prune-empty-group':
            group = req['groupId']
            if any(node['parent_group_id'] == group for node in self.lists.values()):
                raise ConnectorError(409, '群组仍含列表或子群组')
            self.groups[next(source for source, groups in self.groups.items() if group in groups)].remove(group)
            del self.names[group]
            return {'id': group}
        parent = self.lists[req['calendarID']]
        if op == 'snapshot':
            return {'calendars': [parent], 'reminders': list(self.items.values())}
        assert op == 'hierarchy-write'
        self.writes.append(deepcopy(req))
        if not self.drop_write:
            action = req['action']
            if action == 'createGroup':
                self.groups[parent['source']].add(req['newId'])
                self.names[req['newId']] = req['title']
            elif action == 'renameGroup':
                self.names[req['groupId']] = req['title']
            elif action == 'createList':
                i = req['newId'].upper()
                group = req.get('targetGroupId', parent['parent_group_id'])
                if group is not None and group not in self.groups[parent['source']]:
                    raise ConnectorError(409, '目标群组不在同一账户或已删除')
                self.lists[i] = self.node(i, req['title'], parent['source'], group)
            elif action == 'renameList':
                parent['name'] = parent['title'] = req['title']
            elif action in {'deleteList', 'pruneList'}:
                if action == 'pruneList':
                    if set(req['itemIDs']) != self.items.keys() or any(
                        not item['completed'] for item in self.items.values()
                    ):
                        raise ConnectorError(409, '列表事项或完成状态已变化，请刷新')
                    self.items.clear()
                del self.lists[parent['id']]
            elif action == 'createSection':
                parent['sections'].append({'id': req['newId'], 'name': req['title']})
            else:
                s = next(s for s in parent['sections'] if s['id'] == req['sectionId'])
                if action == 'renameSection':
                    s['name'] = req['title']
                else:
                    assert action == 'deleteSection'
                    parent['sections'].remove(s)
        if self.lose_response:
            raise ConnectorError(503, '保存结果尚未确认，请刷新')
        return {}


class HierarchyTests(ConnectorFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.native = self.server.native = HierarchyWorker()

    def edit(self, action, list_id=LIST, **kwargs):
        return self.request('sync', dict(op='editHierarchy', action=action, listId=list_id, **kwargs))

    def test_group_create_recovers_receipt_and_delete_checks_account_and_contents(self):
        args = dict(title='Temporary', requestId=str(uuid.uuid4()))
        self.native.lose_response = True
        self.assertEqual(self.edit('createGroup', **args)[0], 503)
        self.native.lose_response = False
        status, result = self.edit('createGroup', **args)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.native.writes), 1)
        group = result['id']
        self.assertIn(group, self.native.groups['account-a'])
        self.assertEqual(self.edit('renameGroup', groupId=group, expectedTitle='Temporary', title='Edited'),
                         (200, result))
        self.assertEqual(self.edit('deleteGroup', OTHER, groupId=group, expectedTitle='Edited')[0], 409)
        self.assertEqual(self.edit('deleteGroup', groupId=group, expectedTitle='Temporary')[0], 409)
        self.assertEqual(self.edit('deleteGroup', groupId=GROUP, expectedTitle='Project')[0], 409)
        self.assertEqual(self.edit('deleteGroup', groupId=group, expectedTitle='Edited'), (200, result))
        self.assertNotIn(group, self.native.groups['account-a'])

    def test_six_actions_use_identity_not_name(self):
        for reference in (LIST, OTHER):
            parent = self.native.lists[reference]
            fields = dict(title='Reference', requestId=str(uuid.uuid4()))
            status, created = self.edit('createList', reference, **fields)
            self.assertEqual(status, 200)
            i = created['id']
            self.assertNotEqual(i, reference)
            self.assertEqual(self.native.lists[i]['source'], parent['source'])
            self.assertEqual(self.native.lists[i]['parent_group_id'], parent['parent_group_id'])
            self.assertEqual(self.edit('createList', reference, **fields), (200, created))
            self.assertEqual(self.edit('renameList', i, expectedTitle='Reference', title='Changed'), (200, created))
            status, section = self.edit('createSection', i, title='Section', requestId=str(uuid.uuid4()))
            self.assertEqual(status, 200)
            sid = section['id']
            self.assertEqual(self.edit('renameSection', i, sectionId=sid, expectedTitle='Section', title='S'),
                             (200, section))
            self.assertEqual(self.edit('deleteSection', i, sectionId=sid, expectedTitle='S'), (200, section))
            self.assertEqual(self.edit('deleteList', i, expectedTitle='Changed'), (200, created))
        self.assertEqual(len(self.native.writes), 12)

    def test_rename_group_checks_account_original_title_and_readback(self):
        args = dict(expectedTitle='Project', title='Renamed', groupId=EMPTY_GROUP)
        self.assertEqual(self.edit('renameGroup', READ_ONLY, **args)[0], 409)
        self.assertEqual(self.edit('renameGroup', OTHER, **args)[0], 409)
        self.assertEqual(self.edit('renameGroup', **{**args, 'groupId': 'invalid'})[0], 400)
        self.assertFalse(self.native.writes)
        self.assertEqual(self.edit('renameGroup', **args), (200, {'id': EMPTY_GROUP}))
        self.assertEqual(self.native.names[GROUP], 'Project')
        self.assertEqual(self.native.names[FOREIGN_GROUP], 'Project')
        self.assertEqual(self.native.names[EMPTY_GROUP], 'Renamed')
        self.assertEqual(self.edit('renameGroup', **args)[0], 409)
        self.assertEqual(len(self.native.writes), 1)
        self.native.drop_write = True
        with mock.patch('connector.hierarchy_edits.time.sleep'):
            self.assertEqual(self.edit('renameGroup', **{**args, 'groupId': GROUP})[0], 503)

    def test_prune_empty_group_validates_input_and_propagates_native_result(self):
        request = dict(op='pruneEmptyGroup', groupId=EMPTY_GROUP.upper(), expectedTitle='Project')
        with mock.patch.object(self.native, 'request', return_value={'id': EMPTY_GROUP}) as call:
            self.assertEqual(self.request('sync', dict(request, groupId='invalid'))[0], 400)
            self.assertEqual(self.request('sync', dict(request, expectedTitle=''))[0], 400)
            self.assertEqual(self.request('sync', request, token='other')[0], 401)
            call.assert_not_called()
            self.assertEqual(self.request('sync', request), (200, {'id': EMPTY_GROUP}))
            call.assert_called_once_with(dict(op='prune-empty-group', groupId=EMPTY_GROUP, expectedTitle='Project'))
            call.side_effect = ConnectorError(409, '群组仍含列表或子群组')
            self.assertEqual(self.request('sync', dict(request, groupId=GROUP))[0], 409)

    def test_empty_group_explicit_root_foreign_and_missing_group(self):
        for destination in [EMPTY_GROUP, None]:
            args = dict(title='New', targetGroupId=destination, requestId=str(uuid.uuid4()))
            code, result = self.edit('createList', **args)
            self.assertEqual(code, 200)
            self.assertEqual(self.native.lists[result['id']]['parent_group_id'], destination)
            self.assertEqual(self.edit('createList', **{k: v for k, v in args.items() if k != 'targetGroupId'})[0], 409)
        before = set(self.native.lists)
        for destination in [FOREIGN_GROUP, str(uuid.uuid4())]:
            code, result = self.edit('createList', title='New', targetGroupId=destination, requestId=str(uuid.uuid4()))
            self.assertEqual(code, 409)
            self.assertEqual(result['error'], '目标群组不在同一账户或已删除')
        self.assertEqual(set(self.native.lists), before)
        self.assertEqual(self.edit('createList', title='X', targetGroupId='', requestId='a')[0], 400)

    def test_preconditions_are_safe_to_display_and_never_write(self):
        cases = [
            ('renameList', LIST, {'expectedTitle': 'before', 'title': 'X'}, 409, '名称已变化，请刷新'),
            ('deleteList', READ_ONLY, {'expectedTitle': 'Read only'}, 409, '列表只读'),
            ('deleteSection', LIST, {'sectionId': SECTION, 'expectedTitle': 'X'}, 409, '名称已变化，请刷新'),
            ('renameSection', OTHER, {'sectionId': SECTION, 'expectedTitle': 'Before', 'title': 'X'},
             409, '分区已移走或删除'),
            ('createSection', LIST, {'title': 'X'}, 400, '缺少有效的创建请求标识'),
            ('renameList', LIST, {'title': 'X'}, 400, '请提供有效的名称'),
            ('deleteList', 'invalid', {'expectedTitle': 'X'}, 400, '列表或分区标识无效'),
        ]
        for action, i, args, code, error in cases:
            with self.subTest(action=action):
                self.assertEqual(self.edit(action, i, **args), (code, {'ok': False, 'error': error}))
        self.assertFalse(self.native.writes)

    def test_completed_members_and_unavailable_membership_block_deletion(self):
        item = str(uuid.uuid4())
        self.native.items[item] = {'id': item, 'completed': True}
        self.assertEqual(self.edit('deleteList', expectedTitle='Reference')[0], 409)
        args = dict(sectionId=SECTION, expectedTitle='Before')
        for mapping in ({LIST.lower(): {item: SECTION}}, {}):
            self.server.hierarchy.call = mock.Mock(return_value={'memberships': mapping})
            self.assertIn('移出', self.edit('deleteSection', **args)[1]['error'])
        self.server.hierarchy.call = mock.Mock(side_effect=ConnectorError(503, 'unavailable'))
        self.assertIn('移出', self.edit('deleteSection', **args)[1]['error'])
        self.assertFalse(self.native.writes)
        self.server.hierarchy.call = mock.Mock(return_value={'memberships': {LIST.lower(): {}}})
        self.assertEqual(self.edit('deleteSection', **args), (200, {'id': SECTION}))
        self.assertEqual(self.native.writes[-1]['itemIDs'], [item])
        self.assertIn(item, self.native.items)

    def test_prune_list_requires_matching_completed_members(self):
        completed = str(uuid.uuid4())
        active = str(uuid.uuid4())
        self.native.items[completed] = {'id': completed, 'completed': True}
        self.native.items[active] = {'id': active, 'completed': False}
        self.assertEqual(self.edit('pruneList', expectedTitle='Reference')[0], 400)
        self.assertEqual(self.edit('pruneList', expectedTitle='Reference', expectedCompletedIds=[active, active])[0], 400)
        for ids in ([completed], [completed, active]):
            self.assertEqual(self.edit('pruneList', expectedTitle='Reference', expectedCompletedIds=ids)[0], 409)
        self.native.items[active]['completed'] = True
        self.assertEqual(self.edit('pruneList', expectedTitle='Reference',
                                   expectedCompletedIds=[active.upper(), completed]), (200, {'id': LIST}))
        self.assertEqual(self.native.writes[-1]['itemIDs'], sorted([active, completed]))
        self.assertFalse(self.native.items)

    def test_lost_creation_reply_recovers_same_id_after_restart(self):
        for kind in ('List', 'Section'):
            args = dict(title='Created', requestId=str(uuid.uuid4()))
            self.native.lose_response = True
            self.assertEqual(self.edit('create' + kind, **args)[0], 503)
            count = len(self.native.writes)
            i = self.native.writes[-1]['newId']
            self.stop()
            self.start()
            self.native.lose_response = False
            self.assertEqual(self.edit('create' + kind, **args), (200, {'id': i.upper() if kind == 'List' else i}))
            self.assertEqual(self.edit('create' + kind, **{**args, 'title': 'Other'})[0], 409)
            self.assertEqual(len(self.native.writes), count)

    def test_missing_readback_is_not_acknowledged_or_repeated(self):
        self.native.drop_write = True
        args = dict(title='New', requestId='opaque-request-id')
        with mock.patch('connector.hierarchy_edits.time.sleep'):
            for _ in range(2):
                self.assertEqual(self.edit('createList', **args)[0], 503)
            self.assertEqual(self.edit('deleteList', expectedTitle='Reference')[0], 503)
            self.assertEqual(self.edit('renameSection', sectionId=SECTION, expectedTitle='Before', title='X')[0], 503)
        self.assertEqual(len(self.native.writes), 3)
