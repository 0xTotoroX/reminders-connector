#!/usr/bin/env python3
"""以只读方式把本机已同步的 iCloud 提醒事项层级输出为 JSON。"""

import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3


STORE_DIR = (
    Path.home() / "Library/Group Containers/group.com.apple.reminders/Container_v1/Stores"
)
CLOUDKIT_ACCOUNT_TYPE = 2


def section_membership(payload):
    if payload is None:
        return {}

    entries = json.loads(payload)["memberships"]
    memberships = {}
    for entry in sorted(entries, key=lambda entry: entry.get("modifiedOn", 0)):
        section = entry.get("groupID")
        memberships[entry["memberID"].lower()] = (
            section.lower() if section and not entry.get("isObsolete") else None
        )
    return memberships


def ordered_sections(sections, payload):
    if payload is None:
        return sections
    identifiers = json.loads(payload)["orderedIdentifiers"]
    if not isinstance(identifiers, list):
        raise ValueError("无法识别列表的分区顺序")
    ranks = {identifier.lower(): index for index, identifier in enumerate(identifiers)}
    return sorted(sections, key=lambda section: ranks.get(section["id"], len(ranks)))


def read_account(db, account, include_items):
    columns = {row[1] for row in db.execute("PRAGMA table_info(ZREMCDBASELIST)")}
    item_order = "ZREMINDERIDSMERGEABLEORDERING_V2_JSON" if "ZREMINDERIDSMERGEABLEORDERING_V2_JSON" in columns else "NULL"
    rows = db.execute(
        f"""
        SELECT Z_PK AS pk, lower(ZCKIDENTIFIER) AS id, ZNAME AS name, ZISGROUP AS is_group,
               ZPARENTLIST AS parent, ZSECTIONIDSORDERINGASDATA AS section_order,
               ZMEMBERSHIPSOFREMINDERSINSECTIONSASDATA AS membership, {item_order} AS item_order
        FROM ZREMCDBASELIST
        WHERE ZACCOUNT = ? AND ZISGROUP IS NOT NULL AND ZMARKEDFORDELETION = 0
        ORDER BY Z_PK
        """,
        (account["pk"],),
    ).fetchall()
    group_ids = {row["pk"]: row["id"] for row in rows if row["is_group"]}
    sections = defaultdict(list)
    for section in db.execute(
        """
        SELECT s.ZLIST AS list, lower(s.ZCKIDENTIFIER) AS id, s.ZDISPLAYNAME AS name
        FROM ZREMCDBASESECTION s JOIN ZREMCDBASELIST l ON l.Z_PK = s.ZLIST
        WHERE l.ZACCOUNT = ? AND l.ZMARKEDFORDELETION = 0 AND s.ZMARKEDFORDELETION = 0
        ORDER BY s.Z_PK
        """,
        (account["pk"],),
    ):
        sections[section["list"]].append({"id": section["id"], "name": section["name"]})

    groups, lists = [], []
    for row in rows:
        parent = row["parent"] or None
        if parent is not None and parent not in group_ids:
            raise ValueError(f"列表或分组 {row['name']!r} 的上级分组无法解析")
        node = {
            "id": row["id"],
            "name": row["name"],
            "parent_group_id": group_ids.get(parent),
        }
        if row["is_group"]:
            groups.append(node)
            continue

        node["sections"] = ordered_sections(sections[row["pk"]], row["section_order"])
        if include_items:
            node["items"] = read_items(db, row["pk"], section_membership(row["membership"]), row["item_order"])
        lists.append(node)
    return {"name": account["name"], "groups": groups, "lists": lists}


def read_items(db, list_pk, membership, order):
    items = [
        {
            "id": row["id"],
            "title": row["title"],
            "completed": bool(row["completed"]),
            "section_id": membership.get(row["id"]),
        }
        for row in db.execute(
            """
            SELECT lower(ZCKIDENTIFIER) AS id, ZTITLE AS title, ZCOMPLETED AS completed
            FROM ZREMCDREMINDER
            WHERE ZLIST = ? AND ZMARKEDFORDELETION = 0
            ORDER BY Z_PK
            """,
            (list_pk,),
        )
    ]
    if order is None:
        return items
    identifiers = json.loads(order)
    if not isinstance(identifiers, list) or not all(isinstance(value, str) for value in identifiers):
        raise ValueError("无法识别事项顺序")
    ranks = {identifier.lower(): rank for rank, identifier in enumerate(identifiers)}
    return sorted(items, key=lambda item: ranks.get(item["id"], len(ranks)))


def read_reminders(store_dir=STORE_DIR, include_items=False):
    accounts = []
    for path in sorted(Path(store_dir).glob("Data-*.sqlite")):
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            for account in db.execute(
                """
                SELECT a.Z_PK AS pk, a.ZNAME AS name
                FROM ZREMCDOBJECT a JOIN Z_PRIMARYKEY e ON e.Z_ENT = a.Z_ENT
                WHERE e.Z_NAME = 'REMCDAccount' AND a.ZTYPE = ?
                  AND a.ZMARKEDFORDELETION = 0 AND a.ZINACTIVE = 0
                ORDER BY a.Z_PK
                """,
                (CLOUDKIT_ACCOUNT_TYPE,),
            ):
                accounts.append(read_account(db, account, include_items))
    if not accounts:
        raise ValueError("未找到可读的有效 iCloud 提醒事项账户")
    return {"schema_version": 1, "accounts": accounts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-items", action="store_true", help="同时输出事项及其分区 ID")
    args = parser.parse_args()
    try:
        result = read_reminders(include_items=args.include_items)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as error:
        parser.exit(1, f"读取 Apple 提醒事项失败：{error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
