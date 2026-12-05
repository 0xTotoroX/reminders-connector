#!/usr/bin/env python3
# [INPUT] Signed hierarchy and section reader apps, or an authorized native caller.
# [OUTPUT] Reminders hierarchy with explicitly live or cached membership, and edit results.
# [POS] Shared connector adapter for metadata outside EventKit.
# [PROTOCOL] Keep connector/AGENTS.md in sync.
"""通过 ReminderKit 编辑 Apple 提醒事项的分组、分区和归属。"""

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from urllib.parse import urlsplit
from uuid import UUID

from apple_reminders_tree import read_reminders


NATIVE = Path(__file__).resolve().with_name("remctl-private")
HELPER_APP = NATIVE.with_name("Reminders Editor.app")
SECTION_READER = NATIVE.with_name("Reminders Section Reader.app")
MEMBERSHIP_CACHE = Path.home() / "Library/Application Support/RemindersConnector/hierarchy.json"
LEGACY_CACHE = Path.home() / ".local/share/0xTotoro/reminders-meta.json"


def object_id(value):
    try:
        return str(UUID(value))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"需要 UUID：{value}") from error


def name_argument(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("名称不能为空")
    return value


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--route", choices=("auto", "direct", "app"), default="auto",
        help="授权和写入的执行方式，默认优先使用已获授权的调用方",
    )
    commands = cli.add_subparsers(dest="operation", required=True)
    tree = commands.add_parser("tree", help="读取分组、列表和分区")
    tree.add_argument("--include-items", action="store_true", help="同时读取事项和分区归属")
    commands.add_parser("deleted-ids", help="读取已经在 Apple 删除的事项身份")
    commands.add_parser("live-memberships", help="核实分区当前成员")
    native = commands.add_parser("native-tree", help="通过已授权的助手读取当前层级")
    native.add_argument("--include-items", action="store_true", help="同时读取事项 ID 和分区归属")
    commands.add_parser("access", help="查看调用方的 macOS 提醒事项权限")
    commands.add_parser("authorize", help="向 macOS 请求提醒事项权限")
    commands.add_parser("authorize-section-folder", help="请求只读访问提醒事项分区目录")
    commands.add_parser("group-create", help="创建分组").add_argument("name", type=name_argument)

    rename_group = commands.add_parser("group-rename", help="重命名分组")
    rename_group.add_argument("group_id", type=object_id)
    rename_group.add_argument("name", type=name_argument)

    group_list = commands.add_parser("list-group", help="更改列表的所属分组")
    group_list.add_argument("list_id", type=object_id)
    destination = group_list.add_mutually_exclusive_group(required=True)
    destination.add_argument("--group", type=object_id, help="目标分组 UUID")
    destination.add_argument("--ungroup", action="store_true", help="把列表移回顶层")

    create_section = commands.add_parser("section-create", help="在列表中创建分区")
    create_section.add_argument("list_id", type=object_id)
    create_section.add_argument("name", type=name_argument)

    rename_section = commands.add_parser("section-rename", help="重命名分区")
    rename_section.add_argument("section_id", type=object_id)
    rename_section.add_argument("name", type=name_argument)

    move_item = commands.add_parser("item-section", help="更改事项在同一列表内的分区")
    move_item.add_argument("item_id", type=object_id)
    destination = move_item.add_mutually_exclusive_group(required=True)
    destination.add_argument("--section", type=object_id, help="目标分区 UUID")
    destination.add_argument("--unsection", action="store_true", help="移至该列表的未分区区域")
    return cli


@contextmanager
def serialize_writes():
    # 串行化此工具的写入，避免同一列表的两次创建同时更新分区顺序。
    path = Path(tempfile.gettempdir()) / f"apple-reminders-editor-{os.getuid()}.lock"
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "r+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def lookup(tree, kind, identifier):
    matches = []
    for account in tree["accounts"]:
        if kind in ("groups", "lists"):
            matches.extend(
                (node, account, None) for node in account[kind] if node["id"] == identifier
            )
        else:
            for parent in account["lists"]:
                matches.extend(
                    (node, account, parent)
                    for node in parent.get(kind, [])
                    if node["id"] == identifier
                )
    if len(matches) > 1:
        raise ValueError(f"同一个 UUID 指向多个对象：{identifier}")
    return matches[0] if matches else (None, None, None)


def require(tree, kind, identifier):
    node, account, parent = lookup(tree, kind, identifier)
    if node is None:
        raise ValueError(f"找不到有效的 {kind} UUID：{identifier}")
    return node, account, parent


def run_helper_app(app, payload, interactive, timeout):
    with tempfile.TemporaryDirectory(prefix="apple-reminders-editor-") as scratch:
        directory = Path(scratch)
        input_path = directory / "request.json"
        output_path = directory / "response.json"
        error_path = directory / "stderr.txt"
        input_path.write_text(payload, encoding="utf-8")
        output_path.touch()
        error_path.touch()
        # 通过 Launch Services 启动，macOS 将权限请求归给助手自身。
        command = ["/usr/bin/open", "-n"]
        if not interactive:
            command.append("-g")
        command.extend([
            "-a", str(app), "-i", str(input_path),
            "-o", str(output_path), "--stderr", str(error_path),
        ])
        deadline = time.monotonic() + timeout
        launched = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
        # 同一助手可并行执行多个请求。只等待本次启动重定向到私有文件的 JSON。
        while True:
            response = output_path.read_text(encoding="utf-8")
            if response.endswith("\n") or launched.returncode:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            time.sleep(min(0.03, remaining))
        return subprocess.CompletedProcess(
            command, 0 if response.strip() else launched.returncode, response,
            launched.stderr + error_path.read_text(encoding="utf-8"),
        )


def call_reminderkit(request, expected_status, route, timeout=30):
    payload = json.dumps(request)
    try:
        if route == "app":
            process = run_helper_app(HELPER_APP, payload, request["action"] == "request_authorization", timeout)
        else:
            process = subprocess.run(
                [str(NATIVE)], input=payload, capture_output=True, text=True, timeout=timeout,
            )
    except subprocess.TimeoutExpired as error:
        raise ValueError("系统调用超时，结果未确认。请先重新读取再决定是否重试。") from error

    return helper_response(process, expected_status)


def helper_response(process, expected_status):
    try:
        result = json.loads(process.stdout)
    except json.JSONDecodeError as error:
        detail = process.stderr.strip()[-1000:] or f"退出码 {process.returncode}"
        raise ValueError(f"原生提醒事项助手未返回有效结果：{detail}") from error
    if process.returncode or result.get("status") != expected_status:
        raise ValueError(f"系统拒绝操作：{result.get('message', result)}")
    return result


def call_section_reader(action, *, interactive=False, timeout=4):
    payload = json.dumps({"action": action})
    process = run_helper_app(SECTION_READER, payload, interactive, timeout)
    return helper_response(process, "ok")


def reminder_access(preferred_route):
    if preferred_route != "app":
        direct = call_reminderkit({"action": "authorization_status"}, "ok", "direct")
        if preferred_route == "direct" or direct["authorized"]:
            return {**direct, "route": "direct"}
    helper = call_reminderkit({"action": "authorization_status"}, "ok", "app")
    return {**helper, "route": "app"}


def read_native_tree(include_items, route):
    if route == "auto":
        route = reminder_access(route)["route"]
    live_items = include_items
    memberships = None
    if include_items and route == "app" and SECTION_READER.is_dir():
        try:
            memberships = call_section_reader("read_memberships")["memberships"]
        except (ValueError, OSError, subprocess.SubprocessError):
            live_items = False
    try:
        result = call_reminderkit(
            {"action": "read_hierarchy", "includeItems": live_items}, "ok", route,
        )
    except ValueError:
        if not live_items:
            raise
        live_items = False
        result = call_reminderkit({"action": "read_hierarchy", "includeItems": False}, "ok", route)
    if include_items and not live_items:
        return {
            "schema_version": result["schema_version"], "accounts": result["accounts"],
            "section_membership_fresh": False, "section_memberships": load_memberships(),
        }
    if memberships is not None and live_items:
        merge_section_memberships(result["accounts"], memberships)
    return {"schema_version": result["schema_version"], "accounts": result["accounts"]}


def merge_section_memberships(accounts, memberships):
    for account in accounts:
        for node in account["lists"]:
            sections = {section["id"] for section in node["sections"]}
            assignments = memberships.get(node["id"], {})
            for item in node["items"]:
                section_id = assignments.get(item["id"])
                item["section_id"] = section_id if section_id in sections else None


def load_memberships():
    return load_section_cache().get("item_sections", {})


def load_section_cache():
    try:
        return json.loads((MEMBERSHIP_CACHE if MEMBERSHIP_CACHE.is_file() else LEGACY_CACHE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def cache_membership(item_id, section_id):
    cache = load_section_cache()
    memberships = cache.setdefault("item_sections", {})
    if section_id is None:
        memberships.pop(item_id, None)
    else:
        memberships[item_id] = section_id
    MEMBERSHIP_CACHE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=MEMBERSHIP_CACHE.parent, delete=False) as staged:
        temporary = Path(staged.name)
        try:
            json.dump(cache, staged, ensure_ascii=False)
            staged.close()
            temporary.replace(MEMBERSHIP_CACHE)
        finally:
            temporary.unlink(missing_ok=True)


def add_eventkit_item(tree, item_id):
    executable = shutil.which("remindctl") or "/opt/homebrew/bin/remindctl"
    result = subprocess.run(
        [executable, "info", item_id.upper(), "--no-input", "--json"],
        capture_output=True, text=True, timeout=10,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or f"找不到提醒事项：{item_id}")
    item = json.loads(result.stdout)
    if isinstance(item, list):
        item = item[0] if item else {}
    parent, _, _ = require(tree, "lists", str(item.get("listID", "")).lower())
    memberships = tree["section_memberships"]
    section_id = memberships.get(item_id)
    if section_id not in {sec["id"] for sec in parent["sections"]}:
        section_id = None
    parent["items"] = [{"id": item_id, "section_id": section_id}]


def read_current_tree(include_items, route):
    try:
        return read_reminders(include_items=include_items)
    except (PermissionError, ValueError):
        return read_native_tree(include_items, route)


def wait_for_readback(kind, identifier, expected, list_id, route):
    for attempt in range(31):
        tree = read_current_tree(kind == "items", route)
        node, _, parent = lookup(tree, kind, identifier)
        parent_matches = list_id is None or (parent is not None and parent["id"] == list_id)
        if node is not None and parent_matches and all(node.get(key) == value for key, value in expected.items()):
            return node
        if attempt < 30:
            time.sleep(0.15)
    raise ValueError(f"系统报告已保存，但本机回读未确认 UUID {identifier}。请先查看当前状态。")


def apply_edit(args):
    operation = args.operation
    tree = read_current_tree(operation == "item-section", args.route)
    membership_fresh = tree.get("section_membership_fresh", True)
    if not membership_fresh:
        add_eventkit_item(tree, args.item_id)
    node = None
    list_id = None
    expected_status = "updated"
    if operation == "group-create":
        kind = "groups"
        request = {"action": "create_group", "name": args.name}
        expected = {"name": args.name, "parent_group_id": None}
        expected_status = "created"
    elif operation == "group-rename":
        kind = "groups"
        node, _, _ = require(tree, kind, args.group_id)
        request = {"action": "set_list_appearance", "listId": args.group_id, "name": args.name}
        expected = {"name": args.name}
    elif operation == "list-group":
        kind = "lists"
        node, account, _ = require(tree, kind, args.list_id)
        if args.group is not None:
            _, group_account, _ = require(tree, "groups", args.group)
            if account is not group_account:
                raise ValueError("列表和目标分组必须属于同一个 iCloud 账户")
        request = {"action": "set_list_parent_group", "listId": args.list_id, "groupId": args.group}
        expected = {"parent_group_id": args.group}
    elif operation == "section-create":
        kind = "sections"
        parent, _, _ = require(tree, "lists", args.list_id)
        list_id = parent["id"]
        request = {
            "action": "create_section",
            "listId": list_id,
            "name": args.name,
            "existingSectionIds": [section["id"] for section in parent["sections"]],
        }
        expected = {"name": args.name}
        expected_status = "created"
    elif operation == "section-rename":
        kind = "sections"
        node, _, parent = require(tree, kind, args.section_id)
        list_id = parent["id"]
        request = {"action": "rename_section", "sectionId": args.section_id, "name": args.name}
        expected = {"name": args.name}
        expected_status = "renamed"
    else:
        kind = "items"
        node, _, parent = require(tree, kind, args.item_id)
        list_id = parent["id"]
        section_id = args.section or node["section_id"]
        if section_id is not None:
            _, _, section_parent = require(tree, "sections", section_id)
            if list_id is not None and section_parent["id"] != list_id:
                raise ValueError("事项和目标分区必须位于同一个列表")
        action = "assign_section" if args.section else "clear_section"
        request = {"action": action, "id": args.item_id, "sectionId": section_id}
        expected = {"section_id": args.section}

    if node is not None and all(node.get(key) == value for key, value in expected.items()):
        if membership_fresh or args.section is None:
            return {"operation": operation, "status": "unchanged", "verified": membership_fresh, "object": node}

    access = reminder_access(args.route)
    if not access["authorized"]:
        raise ValueError("调用方尚无提醒事项完全访问权限。请先运行 authorize 或在 macOS 设置中授权。")
    saved = call_reminderkit(request, expected_status, access["route"])
    if operation == "item-section":
        cache_membership(args.item_id, args.section)
        if not membership_fresh:
            return {
                "operation": operation, "status": "submitted", "verified": False,
                "object": {"id": args.item_id, **expected},
            }
    if node is not None:
        identifier = node["id"]
    elif operation == "item-section":
        identifier = args.item_id
    else:
        identifier = saved.get("id") or urlsplit(saved.get("sectionURL", "")).path.strip("/")
        try:
            identifier = str(UUID(identifier))
        except ValueError as error:
            raise ValueError("系统报告创建成功，但未返回有效 UUID。请先读取当前层级。") from error
    node = wait_for_readback(kind, identifier, expected, list_id, access["route"])
    return {"operation": operation, "status": "verified", "verified": True, "object": node}


def main():
    cli = parser()
    args = cli.parse_args()
    try:
        if args.operation == "tree":
            result = read_reminders(include_items=args.include_items)
        elif args.operation == "deleted-ids":
            result = call_section_reader("read_deleted_ids")
        elif args.operation == "live-memberships":
            result = call_section_reader("read_memberships")
        elif args.operation == "native-tree":
            result = read_native_tree(args.include_items, args.route)
        elif args.operation == "access":
            result = reminder_access(args.route)
        elif args.operation == "authorize":
            route = reminder_access(args.route)["route"]
            result = call_reminderkit({"action": "request_authorization"}, "ok", route, timeout=125)
            result["route"] = route
            if not result["authorized"]:
                raise ValueError("macOS 尚未授权。请在「系统设置 → 隐私与安全性 → 提醒事项」检查调用方。")
        elif args.operation == "authorize-section-folder":
            result = call_section_reader("authorize_store_scope", interactive=True, timeout=125)
        else:
            with serialize_writes():
                result = apply_edit(args)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError, TypeError, KeyError) as error:
        cli.exit(1, f"Apple 提醒事项操作失败：{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
