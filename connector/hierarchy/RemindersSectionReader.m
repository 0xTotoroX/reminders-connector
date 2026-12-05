// [INPUT] 连接器的目录授权或归属读取请求、本机只读书签。
// [OUTPUT] 授权状态或分区归属 JSON，目录始终以只读方式打开。
// [POS] 连接器内独立签名的沙盒助手，无提醒事项编辑权限。
// [PROTOCOL] 变更时检查 connector/AGENTS.md。

#import <AppKit/AppKit.h>

static void fail(NSString *message) {
    @throw [NSException exceptionWithName:@"RemindersSectionReaderError" reason:message userInfo:nil];
}

#include "reminders-folder-access.h"
#include "reminders-memberships.h"

static NSDictionary *readMemberships(void) {
    NSURL *root = beginRemindersStoresAccess();
    if (!root) fail(@"Reminders section folder access is unavailable");
    @try {
        return totoroLoadMembershipsFrom(root);
    } @finally {
        [root stopAccessingSecurityScopedResource];
    }
}

static NSArray *deletedPairs(void) {
    NSURL *root = beginRemindersStoresAccess();
    if (!root) fail(@"Reminders section folder access is unavailable");
    @try {
        NSError *error = nil;
        NSArray *files = [[NSFileManager defaultManager] contentsOfDirectoryAtURL:root
            includingPropertiesForKeys:nil options:0 error:&error];
        if (!files) fail(error.localizedDescription);
        NSMutableArray *pairs = [NSMutableArray array];
        for (NSURL *file in files) {
            if (![file.lastPathComponent hasPrefix:@"Data-"] || ![file.pathExtension isEqual:@"sqlite"]) continue;
            sqlite3 *db = NULL;
            sqlite3_stmt *stmt = NULL;
            int rc = sqlite3_open_v2(file.fileSystemRepresentation, &db, SQLITE_OPEN_READONLY, NULL);
            if (rc == SQLITE_OK) {
                sqlite3_busy_timeout(db, 1500);
                rc = sqlite3_prepare_v2(db, "SELECT r.ZIDENTIFIER,l.ZIDENTIFIER "
                    "FROM ZREMCDREMINDER r JOIN ZREMCDBASELIST l ON (l.Z_PK=r.ZLIST "
                    "OR (r.ZLIST IS NULL AND r.ZACCOUNT=l.ZACCOUNT AND l.ZISGROUP=0)) "
                    "WHERE r.ZMARKEDFORDELETION=1", -1, &stmt, NULL);
            }
            if (rc == SQLITE_OK) {
                while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
                    if (sqlite3_column_bytes(stmt, 0) != 16 || sqlite3_column_bytes(stmt, 1) != 16) continue;
                    NSUUID *item = [[NSUUID alloc] initWithUUIDBytes:sqlite3_column_blob(stmt, 0)];
                    NSUUID *list = [[NSUUID alloc] initWithUUIDBytes:sqlite3_column_blob(stmt, 1)];
                    [pairs addObject:@[item.UUIDString, list.UUIDString]];
                }
            }
            sqlite3_finalize(stmt);
            sqlite3_close(db);
            if (rc != SQLITE_DONE) fail(@"Could not verify deleted reminders");
        }
        return pairs;
    } @finally {
        [root stopAccessingSecurityScopedResource];
    }
}

static BOOL writeResponse(NSDictionary *response) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:response options:0 error:NULL];
    if (!data) return NO;
    fwrite(data.bytes, 1, data.length, stdout);
    fputc('\n', stdout);
    fflush(stdout);
    return YES;
}

@interface RemindersFolderAuthorization : NSObject <NSApplicationDelegate>
@end

@implementation RemindersFolderAuthorization
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    NSDictionary *response;
    @try {
        response = @{@"status": @"ok", @"authorized": @(authorizeRemindersStores())};
    } @catch (NSException *exception) {
        response = @{@"status": @"error", @"message": exception.reason ?: @"Could not authorize Reminders sections"};
    }
    writeResponse(response);
    [NSApp terminate:nil];
}
@end

static void requestAuthorization(void) {
    __attribute__((objc_precise_lifetime)) RemindersFolderAuthorization *authorization =
        [RemindersFolderAuthorization new];
    [NSApplication sharedApplication];
    [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
    NSApp.delegate = authorization;
    [NSApp run];
}

int main(void) {
    @autoreleasepool {
        NSDictionary *response;
        @try {
            char line[256];
            if (!fgets(line, sizeof(line), stdin)) fail(@"Missing section reader request");
            NSData *payload = [NSData dataWithBytes:line length:strlen(line)];
            id request = [NSJSONSerialization JSONObjectWithData:payload options:0 error:NULL];
            if (![request isKindOfClass:[NSDictionary class]] || [request count] != 1) {
                fail(@"Invalid section reader request");
            }
            id action = request[@"action"];
            if ([action isEqual:@"authorize_store_scope"]) {
                requestAuthorization();
                return 1;
            } else if ([action isEqual:@"read_deleted_ids"]) {
                response = @{@"status": @"ok", @"pairs": deletedPairs()};
            } else if ([action isEqual:@"read_memberships"]) {
                response = @{@"status": @"ok", @"memberships": readMemberships()};
            } else {
                fail(@"Unrecognized section reader request");
            }
        } @catch (NSException *error) {
            response = @{@"status": @"error", @"message": error.reason ?: @"Could not read Reminders sections"};
        }
        return writeResponse(response) ? 0 : 1;
    }
}
