// [INPUT]: 已授权的 ReminderKit store，编辑助手还可读取分区归属数据。
// [OUTPUT]: iCloud 分组、列表、分区、事项顺序及可验证的分区归属。
// [POS]: 独立连接器和 Reminders Editor 共用的只读层级操作。
// [PROTOCOL]: 变更时更新此头部，然后检查 AGENTS.md

#ifndef VOLAIR_LAYOUT_ONLY
#include <sqlite3.h>
#endif

@interface REMStore (TotoroHierarchy)
- (NSArray *)fetchListSectionsForListSectionContext:(id)context error:(NSError **)error;
@end

@interface NSObject (TotoroHierarchyFields)
- (id)storage;
- (id)groupContext;
- (id)sectionContext;
- (NSOrderedSet *)listIDsOrdering;
- (NSOrderedSet *)reminderIDsOrdering;
- (NSArray *)fetchGroupsWithError:(NSError **)error;
- (NSArray *)fetchListsAndSublistsWithError:(NSError **)error;
- (NSArray *)fetchRemindersAndSubtasksWithError:(NSError **)error;
- (id)remObjectID;
- (REMObjectID *)parentListID;
- (BOOL)isGroup;
- (NSString *)name;
- (NSString *)displayName;
@end

static NSString *totoroUUID(id objectID) {
    if ([objectID isKindOfClass:[NSString class]]) {
        objectID = [[NSUUID alloc] initWithUUIDString:objectID];
    }
    if ([objectID isKindOfClass:[NSUUID class]]) return [(NSUUID *)objectID UUIDString].lowercaseString;
    if (![objectID respondsToSelector:@selector(uuid)]) return nil;
    return [[(REMObjectID *)objectID uuid] UUIDString].lowercaseString;
}

static NSArray<NSString *> *totoroOrderedIDs(NSOrderedSet *ordering) {
    if (![ordering isKindOfClass:[NSOrderedSet class]]) return @[];
    NSMutableArray<NSString *> *ids = [NSMutableArray arrayWithCapacity:ordering.count];
    for (id objectID in ordering) {
        NSString *identifier = totoroUUID(objectID);
        if (identifier) [ids addObject:identifier];
    }
    return ids;
}

static NSArray *totoroOrderedNodes(NSArray *nodes, NSArray<NSString *> *ids) {
    NSMutableDictionary<NSString *, NSNumber *> *ranks = [NSMutableDictionary dictionaryWithCapacity:ids.count];
    [ids enumerateObjectsUsingBlock:^(NSString *identifier, NSUInteger rank, BOOL *stop) {
        ranks[identifier] = @(rank);
    }];
    return [nodes sortedArrayWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSDictionary *a, NSDictionary *b) {
        return [(ranks[a[@"id"]] ?: @(NSUIntegerMax)) compare:(ranks[b[@"id"]] ?: @(NSUIntegerMax))];
    }];
}

static NSMutableDictionary *totoroListNode(id list) {
    id storage = [list storage];
    NSString *listID = totoroUUID([list remObjectID]);
    if (!listID) fail(@"ReminderKit list has no UUID");
    return [@{
        @"id": listID,
        @"name": [storage name] ?: @"",
        @"parent_group_id": totoroUUID([storage parentListID]) ?: (id)[NSNull null],
    } mutableCopy];
}

static NSArray *totoroSections(REMStore *store, id list) {
    NSError *error = nil;
    NSArray *sections = [store fetchListSectionsForListSectionContext:[list sectionContext] error:&error];
    if (!sections) fail(error.localizedDescription ?: @"Could not read list sections");
    NSMutableArray *nodes = [NSMutableArray arrayWithCapacity:sections.count];
    for (id section in sections) {
        NSString *sectionID = totoroUUID([section remObjectID]);
        if (!sectionID) fail(@"ReminderKit section has no UUID");
        [nodes addObject:@{@"id": sectionID, @"name": [[section storage] displayName] ?: @""}];
    }
    return nodes;
}

#ifndef VOLAIR_LAYOUT_ONLY
static void totoroReadMemberships(NSURL *file, NSMutableDictionary *memberships) {
    // 单项 ReminderKit 查询也会返回已作废的归属。用只读查询按更新时间应用墓碑。
    const char *query =
        "SELECT lower(l.ZCKIDENTIFIER), lower(json_extract(m.value,'$.memberID')), "
        "lower(json_extract(m.value,'$.groupID')), COALESCE(json_extract(m.value,'$.isObsolete'),0) "
        "FROM ZREMCDBASELIST AS l, "
        "json_each(CAST(l.ZMEMBERSHIPSOFREMINDERSINSECTIONSASDATA AS TEXT),'$.memberships') AS m "
        "WHERE l.ZISGROUP=0 AND l.ZMARKEDFORDELETION=0 "
        "ORDER BY l.Z_PK, COALESCE(json_extract(m.value,'$.modifiedOn'),0), m.key";
    sqlite3 *db = NULL;
    sqlite3_stmt *statement = NULL;
    int result = sqlite3_open_v2(file.fileSystemRepresentation, &db, SQLITE_OPEN_READONLY, NULL);
    if (result == SQLITE_OK) {
        sqlite3_busy_timeout(db, 1500);
        result = sqlite3_prepare_v2(db, query, -1, &statement, NULL);
    }
    if (result == SQLITE_OK) {
        while ((result = sqlite3_step(statement)) == SQLITE_ROW) {
            const char *listID = (const char *)sqlite3_column_text(statement, 0);
            const char *itemID = (const char *)sqlite3_column_text(statement, 1);
            const char *sectionID = (const char *)sqlite3_column_text(statement, 2);
            if (!listID || !itemID) continue;
            NSString *list = @(listID), *item = @(itemID);
            NSMutableDictionary *map = memberships[list];
            if (!map) {
                map = [NSMutableDictionary dictionary];
                memberships[list] = map;
            }
            if (!sectionID || sqlite3_column_int(statement, 3)) {
                [map removeObjectForKey:item];
            } else {
                map[item] = @(sectionID);
            }
        }
    }
    NSString *message = db ? @(sqlite3_errmsg(db)) : @"Could not open Reminders data";
    sqlite3_finalize(statement);
    sqlite3_close(db);
    if (result != SQLITE_DONE) fail(message);
}

static NSDictionary *totoroLoadMemberships(void) {
    NSString *path = [NSHomeDirectory() stringByAppendingPathComponent:
        @"Library/Group Containers/group.com.apple.reminders/Container_v1/Stores"];
    NSURL *root = [NSURL fileURLWithPath:path isDirectory:YES];
    NSError *error = nil;
    NSArray *files = [[NSFileManager defaultManager] contentsOfDirectoryAtURL:root
        includingPropertiesForKeys:nil options:0 error:&error];
    if (!files) fail(error.localizedDescription ?: @"Could not read Reminders data directory");
    NSMutableDictionary *memberships = [NSMutableDictionary dictionary];
    BOOL found = NO;
    for (NSURL *file in files) {
        if (![file.lastPathComponent hasPrefix:@"Data-"] || ![file.pathExtension isEqualToString:@"sqlite"]) continue;
        totoroReadMemberships(file, memberships);
        found = YES;
    }
    if (!found) fail(@"No Reminders data store");
    return memberships;
}

static NSArray *totoroItems(id list, NSArray *sections, NSDictionary *memberships) {
    NSError *error = nil;
    NSArray *items = [list fetchRemindersAndSubtasksWithError:&error];
    if (!items) fail(error.localizedDescription ?: @"Could not read list reminders");
    NSSet *sectionIDs = [NSSet setWithArray:[sections valueForKey:@"id"]];
    NSMutableArray *nodes = [NSMutableArray arrayWithCapacity:items.count];
    for (id item in items) {
        NSString *itemID = totoroUUID([item remObjectID]);
        if (!itemID) fail(@"ReminderKit reminder has no UUID");
        NSString *sectionID = memberships[itemID];
        [nodes addObject:@{
            @"id": itemID,
            @"section_id": sectionID && [sectionIDs containsObject:sectionID] ? sectionID : (id)[NSNull null],
        }];
    }
    return nodes;
}
#endif

static NSDictionary *totoroReadHierarchy(BOOL includeItems) {
    if ([EKEventStore authorizationStatusForEntityType:EKEntityTypeReminder] != EKAuthorizationStatusFullAccess) {
        fail(@"Reminders Editor needs full Reminders access");
    }
    REMStore *store = [NSClassFromString(@"REMStore") new];
    if (![store respondsToSelector:@selector(fetchAccountsWithError:)]) fail(@"ReminderKit layout is unavailable");
    NSError *error = nil;
    NSArray *accounts = [store fetchAccountsWithError:&error];
    if (!accounts) fail(error.localizedDescription ?: @"Could not read Reminders accounts");
#ifdef VOLAIR_LAYOUT_ONLY
    (void)includeItems;
#else
    NSDictionary *memberships = includeItems ? totoroLoadMemberships() : nil;
#endif
    NSMutableArray *result = [NSMutableArray array];
    for (id account in accounts) {
        id storage = [account storage];
        if ([[storage valueForKey:@"type"] integerValue] != 2 || [[storage valueForKey:@"inactive"] boolValue]) continue;

        error = nil;
        NSArray *groups = [[account groupContext] fetchGroupsWithError:&error];
        if (!groups) fail(error.localizedDescription ?: @"Could not read list groups");
        NSArray *lists = [account fetchListsAndSublistsWithError:&error];
        if (!lists) fail(error.localizedDescription ?: @"Could not read reminder lists");
        NSArray<NSString *> *listOrder = [account respondsToSelector:@selector(listIDsOrdering)]
            ? totoroOrderedIDs([account listIDsOrdering]) : @[];

        NSMutableArray *groupNodes = [NSMutableArray arrayWithCapacity:groups.count];
        for (id group in groups) [groupNodes addObject:totoroListNode(group)];
        NSMutableArray *listNodes = [NSMutableArray arrayWithCapacity:lists.count];
        for (id list in lists) {
            if ([[list storage] isGroup]) continue;
            NSMutableDictionary *node = totoroListNode(list);
            NSArray *sections = totoroSections(store, list);
            node[@"sections"] = sections;
            if ([list respondsToSelector:@selector(reminderIDsOrdering)]) {
                node[@"item_order"] = totoroOrderedIDs([list reminderIDsOrdering]);
            }
#ifndef VOLAIR_LAYOUT_ONLY
            if (includeItems) node[@"items"] = totoroItems(list, sections, memberships[node[@"id"]]);
#endif
            [listNodes addObject:node];
        }
        [result addObject:@{
            @"name": [storage name] ?: @"",
            @"groups": totoroOrderedNodes(groupNodes, listOrder),
            @"lists": totoroOrderedNodes(listNodes, listOrder),
        }];
    }
    if (!result.count) fail(@"No active iCloud Reminders account");
    return @{@"status": @"ok", @"schema_version": @1, @"accounts": result};
}
