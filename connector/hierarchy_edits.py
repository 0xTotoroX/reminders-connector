"""Checked edits to Apple groups, lists and sections through the signed connector worker."""
import json
import sqlite3
import time
import uuid

from .backend import ConnectorError, field_dict, require_id


LIST_DELETIONS = {'deleteList', 'pruneList'}
GROUP_EDITS = {'renameGroup', 'deleteGroup'}
ACTIONS = {'createSection', 'renameSection', 'deleteSection', 'createList', 'renameList', 'createGroup'} | LIST_DELETIONS | GROUP_EDITS
MOVE_FIRST = '请先移出分区内的所有事项'
UNCERTAIN = '保存结果尚未确认，请刷新'


def prune_empty_group(service, body):
    try:
        group_id = str(uuid.UUID(require_id(body.get('groupId'))))
    except (ValueError, ConnectorError):
        raise ConnectorError(400, '群组标识无效') from None
    title = body.get('expectedTitle')
    if not isinstance(title, str) or not title.strip() or len(title.encode()) > 4096:
        raise ConnectorError(400, '请提供有效的名称')
    return service.native.request({'op': 'prune-empty-group', 'groupId': group_id, 'expectedTitle': title})


def checked_request(body):
    action = body.get('action')
    if not isinstance(action, str) or action not in ACTIONS:
        raise ConnectorError(400, '未知的层级操作')
    args = {'action': action}
    for key in ('listId', 'sectionId'):
        required = key == 'listId' or action in {'renameSection', 'deleteSection'}
        if required:
            try:
                args[key] = str(uuid.UUID(require_id(body.get(key))))
            except (ValueError, ConnectorError):
                raise ConnectorError(400, '列表或分区标识无效') from None
        elif body.get(key) is not None:
            raise ConnectorError(400, '此操作无需分区标识')
    if action in GROUP_EDITS:
        try:
            args['groupId'] = str(uuid.UUID(require_id(body.get('groupId'))))
        except (ValueError, ConnectorError):
            raise ConnectorError(400, '群组标识无效') from None
    elif 'groupId' in body:
        raise ConnectorError(400, '此操作无需群组标识')
    if 'targetGroupId' in body:
        if action != 'createList':
            raise ConnectorError(400, '仅新建列表可指定群组')
        group = body['targetGroupId']
        try:
            args['targetGroupId'] = None if group is None else str(uuid.UUID(require_id(group)))
        except (ValueError, ConnectorError):
            raise ConnectorError(400, '群组标识无效') from None
    if action == 'pruneList':
        ids = body.get('expectedCompletedIds')
        if not isinstance(ids, list):
            raise ConnectorError(400, '缺少原列表的已完成事项标识')
        try:
            args['itemIDs'] = sorted({str(uuid.UUID(require_id(i))) for i in ids})
        except (ValueError, ConnectorError):
            raise ConnectorError(400, '已完成事项标识无效') from None
        if len(args['itemIDs']) != len(ids):
            raise ConnectorError(400, '已完成事项标识重复')
    for key, required in [('title', action.startswith(('create', 'rename'))),
                          ('expectedTitle', not action.startswith('create'))]:
        if required:
            value = body.get(key)
            if not isinstance(value, str) or not value.strip() or len(value.encode()) > 4096:
                raise ConnectorError(400, '请提供有效的名称')
            args[key] = value
    return args


def layout_lists(service, args, identifier=None):
    ids = [args['listId']]
    if identifier and args['action'] == 'createList':
        ids.append(identifier)
    snapshot = service.native.request({'op': 'hierarchy-layout', 'listIDs': ids,
                                       'groupId': identifier if args['action'] == 'createGroup' else args.get('groupId'),
                                       'sections': args['action'].endswith('Section')})
    # Both sources must have been read successfully. A fallback tree cannot prove absence.
    calendars = {c['id'].lower(): c for c in snapshot['calendars']}
    lists = {row['id'].lower(): row for row in snapshot['lists']}
    return calendars, lists


def roster(service, calendar_id):
    state = service.native.request({'op': 'snapshot', 'calendarID': calendar_id})
    if not any(c['id'] == calendar_id and c['writable'] for c in state['calendars']):
        raise ConnectorError(409, '列表已失效或只读')
    return {r['id'].lower() for r in state['reminders']}


def target(calendars, lists, args):
    key = args['listId']
    if key not in calendars or key not in lists:
        raise ConnectorError(409, '列表或所属群组不可用')
    calendar, node = calendars[key], lists[key]
    if not calendar['writable']:
        raise ConnectorError(409, '列表只读')
    selected = node
    if 'groupId' in args:
        selected = node.get('selectedGroup')
        if not selected or selected['id'].lower() != args['groupId']:
            raise ConnectorError(409, '群组已移走或删除')
    if 'sectionId' in args:
        selected = next((s for s in node['sections'] if s['id'].lower() == args['sectionId']), None)
        if selected is None:
            raise ConnectorError(409, '分区已移走或删除')
    if 'expectedTitle' in args and selected['name'] != args['expectedTitle']:
        raise ConnectorError(409, '名称已变化，请刷新')
    return calendar, node


def readback(service, args, identifier, source, group, item_ids):
    action = args['action']
    for attempt in range(4):
        if attempt:
            time.sleep(0.12 * attempt)
        calendars, lists = layout_lists(service, args, identifier)
        if action.endswith('List'):
            node, cal = lists.get(identifier), calendars.get(identifier)
            if action in LIST_DELETIONS:
                if node is None and cal is None:
                    return {'id': args['listId'].upper()}
            elif (node and cal and cal['source'] == source and node['parent_group_id'] == group
                  and node['name'] == cal['title'] == args['title']):
                return {'id': cal['id']}
        else:
            node, cal = lists.get(args['listId']), calendars.get(args['listId'])
            if not node or not cal or cal['source'] != source:
                continue
            if action in {'createGroup', 'renameGroup'}:
                selected = node.get('selectedGroup')
                if selected and selected['id'].lower() == identifier and selected['name'] == args['title']:
                    return {'id': identifier}
                continue
            section = next((s for s in node['sections'] if s['id'].lower() == identifier), None)
            if action == 'deleteSection':
                if section is None and item_ids <= roster(service, cal['id']):
                    return {'id': identifier}
            elif section and section['name'] == args['title']:
                return {'id': identifier}
    raise ConnectorError(503, UNCERTAIN)


def edit(service, args, context, create_id=None):
    action = args['action']
    calendar, node = context
    identifier = create_id or args.get('sectionId') or args.get('groupId') or args['listId']
    source = calendar['source']
    group = args.get('groupId', args.get('targetGroupId', node['parent_group_id']))
    item_ids = set()
    request = dict(args, op='hierarchy-write', calendarID=calendar['id'], groupId=group)
    if create_id:
        request['newId'] = create_id
    if action in {'deleteSection', 'deleteList'}:
        item_ids = roster(service, calendar['id'])
        if action == 'deleteList' and item_ids:
            raise ConnectorError(409, '列表含有事项，无法删除')
        if action == 'deleteSection' and item_ids:
            try:
                memberships = service.hierarchy.call('live-memberships')['memberships'][args['listId']]
            except (ConnectorError, KeyError):
                raise ConnectorError(409, '无法确认分区为空，请先移出事项') from None
            if args['sectionId'] in memberships.values():
                raise ConnectorError(409, MOVE_FIRST)
        request['itemIDs'] = sorted(item_ids)
    service.native.request(request)
    try:
        return readback(service, args, identifier, source, group, item_ids)
    except ConnectorError:
        # The worker already saved; never release a creation receipt on a readback failure.
        raise ConnectorError(503, UNCERTAIN) from None


def edit_hierarchy(service, body):
    args = checked_request(field_dict(body))
    if not args['action'].startswith('create'):
        context = target(*layout_lists(service, args), args)
        if args['action'] == 'deleteGroup':
            return prune_empty_group(service, args)
        return edit(service, args, context)
    try:
        key = require_id(body.get('requestId'))
    except ConnectorError:
        raise ConnectorError(400, '缺少有效的创建请求标识') from None
    signature = json.dumps(args, sort_keys=True)
    with sqlite3.connect(service.database) as db:
        row = db.execute('SELECT request, object_id, result, source, group_id FROM hierarchy_creates WHERE id=?', (key,)).fetchone()
        if row:
            if row[0] != signature:
                raise ConnectorError(409, '创建标识已用于其他请求')
            if row[2]:
                return json.loads(row[2])
            # Recover the reserved UUID in its original destination, even after the reference moves.
            result = readback(service, args, row[1], row[3], row[4], set())
        else:
            context = target(*layout_lists(service, args), args)
            calendar, node = context
            group = args.get('targetGroupId', node['parent_group_id'])
            identifier = str(uuid.uuid4())
            db.execute('INSERT INTO hierarchy_creates (id, request, object_id, source, group_id) '
                       'VALUES (?, ?, ?, ?, ?)', (key, signature, identifier, calendar['source'], group))
            db.commit()
            try:
                result = edit(service, args, context, identifier)
            except ConnectorError as error:
                if error.status < 500:
                    db.execute('DELETE FROM hierarchy_creates WHERE id=?', (key,))
                    db.commit()
                raise
        db.execute('UPDATE hierarchy_creates SET result=? WHERE id=?', (json.dumps(result), key))
        return result
