// [INPUT] 已授权只读访问的 Apple 提醒事项 Stores 目录。
// [OUTPUT] 清单、事项和分区的归属映射，按修改时间应用系统墓碑。
// [POS] 独立分区助手和原生读取路径共用的 SQLite 查询。
// [PROTOCOL] 变更时检查 connector/AGENTS.md。

#include <sqlite3.h>

static void totoroReadMemberships(NSURL *file, NSMutableDictionary *memberships) {
    // 单项 ReminderKit 查询也会返回已作废的归属。用只读查询按更新时间应用墓碑。
    const char *query =
        "SELECT lower(l.ZCKIDENTIFIER), lower(json_extract(m.value,'$.memberID')), "
        "lower(json_extract(m.value,'$.groupID')), COALESCE(json_extract(m.value,'$.isObsolete'),0) "
        "FROM ZREMCDBASELIST AS l LEFT JOIN "
        "json_each(CAST(l.ZMEMBERSHIPSOFREMINDERSINSECTIONSASDATA AS TEXT),'$.memberships') AS m ON 1 "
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
            if (!listID) continue;
            NSString *list = @(listID);
            NSMutableDictionary *map = memberships[list];
            if (!map) {
                map = [NSMutableDictionary dictionary];
                memberships[list] = map;
            }
            if (!itemID) continue;
            NSString *item = @(itemID);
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

static NSDictionary *totoroLoadMembershipsFrom(NSURL *root) {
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
