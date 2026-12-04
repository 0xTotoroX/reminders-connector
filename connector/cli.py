"""[INPUT] rem command line arguments and private connector discovery.
[OUTPUT] Apple Reminders data and command results as JSON.
[POS] Compatible user-facing reminder commands through one background service.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
import argparse
from datetime import datetime
import json
import sys
from urllib.parse import quote, urlencode
import uuid

from .client import request

PRIORITY = {'none': 0, 'low': 9, 'medium': 5, 'high': 1}


def parser():
    cli = argparse.ArgumentParser(prog='rem', description='Apple 提醒事项命令行')
    sub = cli.add_subparsers(dest='command', required=True)
    access = sub.add_parser('access')
    access.add_argument('--route', choices=('auto', 'direct', 'app'), default='app')
    tree = sub.add_parser('tree')
    tree.add_argument('--include-items', action='store_true')
    tree.add_argument('--incomplete', action='store_true')
    tree.add_argument('--group')

    for name in ('add', 'edit'):
        item = sub.add_parser(name)
        item.add_argument('title' if name == 'add' else 'id')
        if name == 'edit':
            item.add_argument('--title')
            item.add_argument('--clear-url', action='store_true')
            item.add_argument('--clear-due', action='store_true')
            done = item.add_mutually_exclusive_group()
            done.add_argument('--complete', action='store_true')
            done.add_argument('--incomplete', action='store_true')
        item.add_argument('--list', dest='list_name')
        item.add_argument('--list-id')
        item.add_argument('--notes')
        item.add_argument('--url')
        item.add_argument('--due')
        item.add_argument('--priority', choices=PRIORITY)
        section = item.add_mutually_exclusive_group()
        section.add_argument('--section')
        if name == 'edit':
            section.add_argument('--unsection', action='store_true')
        else:
            item.add_argument('--request-id', type=uuid.UUID)

    for name in ('done', 'undo', 'delete'):
        sub.add_parser(name).add_argument('id')
    for name, fields in {
        'group-create': ['name'], 'group-rename': ['group_id', 'name'],
        'list-create': ['name'], 'list-group': ['list_id'],
        'section-create': ['list_id', 'name'], 'section-rename': ['section_id', 'name'],
        'item-section': ['item_id'],
    }.items():
        action = sub.add_parser(name)
        for field in fields:
            action.add_argument(field)
        if name == 'list-create':
            action.add_argument('--group')
        elif name == 'list-group':
            group = action.add_mutually_exclusive_group(required=True)
            group.add_argument('--group')
            group.add_argument('--ungroup', action='store_true')
        elif name == 'item-section':
            section = action.add_mutually_exclusive_group(required=True)
            section.add_argument('--section')
            section.add_argument('--unsection', action='store_true')
    return cli


def tree(incomplete=False, group=None):
    query = {'include_completed': str(not incomplete).lower()}
    if group:
        query['group'] = group
    return request('GET', '/api/reminders/tree?' + urlencode(query))


def list_id(args):
    if args.list_id:
        lists = [row for account in tree()['accounts'] for row in account['lists']]
        actual = [row['id'] for row in lists if row['id'].casefold() == args.list_id.casefold()]
        if len(actual) == 1:
            return actual[0]
        raise ValueError('未找到指定列表')
    if args.list_name or args.command == 'add':
        lists = [row for account in tree()['accounts'] for row in account['lists'] if row.get('writable')]
        desired = [row for row in lists if row['name'] == args.list_name] if args.list_name else lists
        if not desired or (args.list_name and len(desired) != 1):
            raise ValueError('请选择唯一的可写列表')
        return desired[0]['id']
    return None


def fields(args):
    payload = {attr: getattr(args, attr) for attr in ('title', 'notes', 'url') if getattr(args, attr) is not None}
    if args.priority:
        payload['priority'] = PRIORITY[args.priority]
    if args.due:
        timestamp = datetime.fromisoformat(args.due.replace('Z', '+00:00'))
        payload['due'] = {'year': timestamp.year, 'month': timestamp.month, 'day': timestamp.day}
        if len(args.due) > 10:
            if timestamp.tzinfo is not None:
                timestamp = timestamp.astimezone()
            payload['due'] = {'year': timestamp.year, 'month': timestamp.month, 'day': timestamp.day,
                              'hour': timestamp.hour, 'minute': timestamp.minute}
    for attr in ('clear_url', 'clear_due'):
        if getattr(args, attr, False):
            payload[attr[6:]] = None
    if getattr(args, 'complete', False) or getattr(args, 'incomplete', False):
        payload['completed'] = args.complete
    if target := list_id(args):
        payload['list_id'] = target
    return payload


def organize(operation, arguments):
    return request('POST', '/api/reminders/organize', {'operation': operation, 'arguments': arguments})


def item_path(value):
    return '/api/reminders/items/' + quote(value, safe='')


def handle(args):
    command = args.command
    if command == 'tree':
        data = tree(args.incomplete, args.group)
        if not args.include_items:
            for account in data['accounts']:
                for row in account['lists']:
                    row.pop('items', None)
        return data
    if command == 'access':
        return request('POST', '/api/reminders/sync', {'op': 'status'})
    if command in ('add', 'edit'):
        payload = fields(args)
        if command == 'add':
            payload['request_id'] = str(args.request_id or uuid.uuid4())
            result = request('POST', '/api/reminders/items', payload)
        else:
            result = request('PATCH', item_path(args.id), payload) if payload else {'id': args.id}
        if args.section or getattr(args, 'unsection', False):
            target = ['--section', args.section] if args.section else ['--unsection']
            organize('item-section', [result['id'], *target])
        return result
    if command in ('done', 'undo'):
        return request('PATCH', item_path(args.id), {'completed': command == 'done'})
    if command == 'delete':
        return request('DELETE', item_path(args.id))
    arguments = [value for key, value in vars(args).items()
                 if key in ('name', 'group_id', 'list_id', 'section_id', 'item_id') and value]
    if getattr(args, 'group', None):
        if command != 'list-create':
            arguments.append('--group')
        arguments.append(args.group)
    for option in ('ungroup', 'unsection'):
        if getattr(args, option, False):
            arguments.append('--' + option)
    if getattr(args, 'section', None):
        arguments.extend(['--section', args.section])
    return organize(command, arguments)


def main():
    args = parser().parse_args()
    try:
        print(json.dumps(handle(args), ensure_ascii=False, indent=2))
        return 0
    except (RuntimeError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
