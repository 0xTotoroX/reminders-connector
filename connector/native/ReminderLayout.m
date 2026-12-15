// [INPUT]: The connector's Reminders authorization and optional ReminderKit.
// [OUTPUT]: List structure, ordering and checked group, list and section changes.
// [POS]: Shared layout reader running inside the connector's signed EventKit worker.
// [PROTOCOL]: Keep connector/AGENTS.md in sync.
#import "ReminderLayout.h"

#import <EventKit/EventKit.h>
#include <dlfcn.h>

@interface REMObjectID : NSObject
@property (readonly) NSUUID *uuid;
@end

@interface REMStore : NSObject
- (NSArray *)fetchAccountsWithError:(NSError **)error;
@end

__attribute__((noreturn)) static void fail(NSString *message) {
    @throw [NSException exceptionWithName:@"VolairReminderLayout" reason:message userInfo:nil];
}

#define VOLAIR_LAYOUT_ONLY
#include "../hierarchy/reminders-hierarchy.h"

static BOOL loadReminderKit(void) {
    static dispatch_once_t once;
    static void *framework;
    dispatch_once(&once, ^{
        framework = dlopen("/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", RTLD_LAZY | RTLD_LOCAL);
    });
    return framework != NULL;
}

NSData *VolairReadReminderLayout(void) {
    if (!loadReminderKit()) return nil;
    @try {
        return [NSJSONSerialization dataWithJSONObject:totoroReadHierarchy(NO) options:0 error:NULL];
    } @catch (NSException *exception) {
        return nil;
    }
}

@interface NSObject (PalbooSectionWrite)
- (id)initWithStore:(id)store;
- (id)updateListSection:(id)section;
- (void)removeFromList;
- (BOOL)saveSynchronouslyWithError:(NSError **)error;
@end

BOOL VolairRemoveEmptySection(NSString *listID, NSString *sectionID, NSArray<NSString *> *itemIDs) {
    if (!loadReminderKit()) return NO;
    @try {
        REMStore *store = [NSClassFromString(@"REMStore") new];
        NSError *error = nil;
        for (id account in [store fetchAccountsWithError:&error]) {
            for (id list in [account fetchListsAndSublistsWithError:&error]) {
                if (![totoroUUID([list remObjectID]) isEqual:listID.lowercaseString]) continue;
                if ([[[list storage] valueForKey:@"shouldCategorizeGroceryItems"] boolValue]) return NO;
                NSArray *items = [list fetchRemindersAndSubtasksWithError:&error];
                if (!items || error) return NO;
                NSMutableSet *actual = [NSMutableSet set];
                for (id item in items) [actual addObject:totoroUUID([item remObjectID])];
                if (![actual isEqualToSet:[NSSet setWithArray:itemIDs]]) return NO;
                for (id section in [store fetchListSectionsForListSectionContext:[list sectionContext] error:&error]) {
                    if (![totoroUUID([section remObjectID]) isEqual:sectionID.lowercaseString]) continue;
                    id save = [[NSClassFromString(@"REMSaveRequest") alloc] initWithStore:store];
                    id edit = [save updateListSection:section];
                    if (!edit) return NO;
                    [edit removeFromList];
                    return [save saveSynchronouslyWithError:&error] && !error;
                }
            }
        }
    } @catch (NSException *exception) { return NO; }
    return NO;
}

static id groupInAccount(id account, NSString *identifier) {
    NSError *error = nil;
    NSArray *groups = [[account groupContext] fetchGroupsWithError:&error];
    if (!groups || error) fail(@"无法核对目标群组");
    for (id group in groups) {
        if ([totoroUUID([group remObjectID]) isEqual:identifier]) return group;
    }
    return nil;
}

// A hierarchy edit only needs the selected lists. Other accounts (including local ones)
// need not support iCloud ordering or expose section metadata for list-only operations.
NSArray<NSDictionary *> *VolairReadEditLists(NSArray<NSString *> *identifiers, BOOL withSections, NSString *groupID) {
    if (!loadReminderKit()) return nil;
    @try {
        REMStore *store = [NSClassFromString(@"REMStore") new];
        NSError *error = nil;
        NSArray *accounts = [store fetchAccountsWithError:&error];
        if (!accounts || error) return nil;
        NSMutableArray *result = [NSMutableArray array];
        for (id account in accounts) {
            if ([[[account storage] valueForKey:@"inactive"] boolValue]) continue;
            NSArray *lists = [account fetchListsAndSublistsWithError:&error];
            if (!lists || error) return nil;
            for (id list in lists) {
                if (![identifiers containsObject:totoroUUID([list remObjectID])] || [[list storage] isGroup]) continue;
                NSMutableDictionary *node = totoroListNode(list);
                if (groupID) {
                    id group = groupInAccount(account, groupID);
                    if (group) node[@"selectedGroup"] = totoroListNode(group);
                }
                if (withSections) node[@"sections"] = totoroSections(store, list);
                [result addObject:node];
            }
        }
        return result;
    } @catch (NSException *exception) {
        return nil;
    }
}

@interface NSObject (VolairHierarchyWrite)
+ (id)objectIDWithURL:(NSURL *)url;
- (id)updateAccount:(id)account;
- (id)updateList:(id)list;
- (id)addListWithName:(NSString *)name toAccountChangeItem:(id)account listObjectID:(id)objectID;
- (id)addGroupWithName:(NSString *)name toAccountGroupContextChangeItem:(id)context groupObjectID:(id)objectID;
- (void)addListChangeItem:(id)change;
- (void)setParentOwnerID:(id)objectID;
- (void)setParentSubContainerID:(id)objectID;
- (void)removeFromParentWithAccountChangeItem:(id)account;
- (id)sectionsContextChangeItem;
- (id)addListSectionWithDisplayName:(NSString *)name toListSectionContextChangeItem:(id)context
                 listSectionObjectID:(id)objectID;
- (void)setUnsavedSectionIDsOrdering:(NSArray *)ordering;
- (void)setShouldUpdateSectionsOrdering:(BOOL)value;
- (void)setDisplayName:(NSString *)title;
- (void)setName:(NSString *)name;
- (BOOL)isCompleted;
@end

static BOOL deletesList(NSString *action) {
    return [action isEqual:@"deleteList"] || [action isEqual:@"pruneList"];
}

static NSString *checkListDeletion(NSDictionary *request, id list) {
    NSError *error = nil;
    NSArray *items = [list fetchRemindersAndSubtasksWithError:&error];
    if (!items || error) return @"无法核对列表事项";
    if ([request[@"action"] isEqual:@"deleteList"]) {
        return items.count ? @"列表含有事项，无法删除" : nil;
    }
    NSMutableSet *ids = [NSMutableSet set];
    for (id item in items) {
        id storage = [item storage];
        NSString *identifier = totoroUUID([item remObjectID]);
        if (!identifier || ![storage respondsToSelector:@selector(isCompleted)])
            return @"无法核对事项的完成状态";
        if (![storage isCompleted]) return @"列表还有未完成事项";
        [ids addObject:identifier];
    }
    if (ids.count != items.count || ![ids isEqualToSet:[NSSet setWithArray:request[@"itemIDs"]]])
        return @"列表事项已变化，请刷新";
    return nil;
}

static BOOL activeICloudAccount(id account) {
    id storage = [account storage];
    return [[storage valueForKey:@"type"] integerValue] == 2 &&
        ![[storage valueForKey:@"inactive"] boolValue];
}

static id findICloudGroup(REMStore *store, NSString *identifier, id __autoreleasing *owner) {
    NSError *error = nil;
    NSArray *accounts = [store fetchAccountsWithError:&error];
    if (!accounts || error) fail(@"无法核对提醒事项账户");
    id found = nil;
    for (id account in accounts) {
        if (!activeICloudAccount(account)) continue;
        id group = groupInAccount(account, identifier);
        if (!group) continue;
        if (found) fail(@"群组身份不唯一，无法删除");
        found = group;
        if (owner) *owner = account;
    }
    return found;
}

NSString *VolairPruneEmptyGroup(NSString *groupID, NSString *expectedTitle, NSInteger *status) {
    *status = 409;
    if (!loadReminderKit()) return @"系统暂不支持层级编辑";
    @try {
        REMStore *store = [NSClassFromString(@"REMStore") new];
        id account = nil;
        id group = findICloudGroup(store, groupID, &account);
        if (!group) return nil; // A prior request may have succeeded before its receipt arrived.
        if (![[group storage] isGroup] || ![[[group storage] name] isEqual:expectedTitle])
            return @"群组已变化，请刷新";
        NSError *error = nil;
        NSArray *lists = [account fetchListsAndSublistsWithError:&error];
        if (!lists || error) return @"无法核对群组下属列表";
        NSArray *groups = [[account groupContext] fetchGroupsWithError:&error];
        if (!groups || error) return @"无法核对群组下属群组";
        for (id child in [lists arrayByAddingObjectsFromArray:groups]) {
            id parent = [[child storage] parentListID];
            NSString *parentID = totoroUUID(parent);
            if (parent && !parentID) return @"无法核对群组层级";
            if ([parentID isEqual:groupID]) return @"群组仍含列表或子群组";
        }
        id save = [[NSClassFromString(@"REMSaveRequest") alloc] initWithStore:store];
        id change = [save updateList:group];
        id accountChange = [save updateAccount:account];
        if (!change || !accountChange) return @"群组暂不可删除";
        [change removeFromParentWithAccountChangeItem:accountChange];
        *status = 503;
        if ([save saveSynchronouslyWithError:&error] && !error) {
            for (NSUInteger attempt = 0; attempt < 4; attempt++) {
                if (attempt) [NSThread sleepForTimeInterval:0.12 * attempt];
                REMStore *readback = [NSClassFromString(@"REMStore") new];
                if (!findICloudGroup(readback, groupID, NULL)) return nil;
            }
        }
    } @catch (NSException *exception) {
        if (*status != 503) return @"无法核对群组或系统暂不支持此层级操作";
    }
    return @"保存结果尚未确认，请刷新";
}

static id newHierarchyID(NSString *kind, NSString *identifier) {
    NSUUID *uuid = [[NSUUID alloc] initWithUUIDString:identifier];
    if (!uuid) return nil;
    NSString *url = [NSString stringWithFormat:@"x-apple-reminderkit://%@/%@", kind, uuid.UUIDString];
    return [NSClassFromString(@"REMObjectID") objectIDWithURL:[NSURL URLWithString:url]];
}

static NSString *stageHierarchyChange(NSDictionary *req, REMStore *store, id account, id list, id save) {
    NSString *action = req[@"action"];
    NSError *error = nil;
    id storage = [list storage];
    if ([storage isGroup]) return @"请选择普通列表";
    if ([action isEqual:@"createGroup"]) {
        if (!activeICloudAccount(account)) return @"请选择可写的 iCloud 列表";
        id objectID = newHierarchyID(@"REMCDList", req[@"newId"]);
        id context = [[save updateAccount:account] groupContext];
        if (!objectID || !context) return @"群组暂不可创建";
        id change = [save addGroupWithName:req[@"title"] toAccountGroupContextChangeItem:context groupObjectID:objectID];
        if (!change || ![totoroUUID([change remObjectID]) isEqual:req[@"newId"]]) return @"无法确认新群组标识";
        [change setParentOwnerID:[account remObjectID]];
        return nil;
    }
    if ([action isEqual:@"renameGroup"]) {
        id group = groupInAccount(account, req[@"groupId"]);
        if (!group) return @"目标群组不在同一账户或已删除";
        if (![[[group storage] name] isEqual:req[@"expectedTitle"]]) return @"名称已变化，请刷新";
        id change = [save updateList:group];
        if (!change) return @"群组暂不可编辑";
        [change setName:req[@"title"]];
        return nil;
    }
    if ([action hasSuffix:@"List"]) {
        if ([action isEqual:@"createList"]) {
            id parent = [storage parentListID];
            if (!req[@"targetGroupId"]) {
                if (![(totoroUUID(parent) ?: (id)NSNull.null) isEqual:req[@"groupId"]])
                    return @"参考列表已移动，请刷新";
            } else {
                parent = nil;
                if (req[@"targetGroupId"] != NSNull.null) {
                    parent = [groupInAccount(account, req[@"targetGroupId"]) remObjectID];
                    if (!parent) return @"目标群组不在同一账户或已删除";
                }
            }
            id objectID = newHierarchyID(@"REMCDList", req[@"newId"]);
            id accountChange = [save updateAccount:account];
            if (!objectID || !accountChange) return @"无法确认创建位置";
            id change = [save addListWithName:req[@"title"] toAccountChangeItem:accountChange listObjectID:objectID];
            if (!change || ![totoroUUID([change remObjectID]) isEqual:req[@"newId"]]) return @"无法确认新列表标识";
            [change setParentOwnerID:[account remObjectID]];
            [accountChange addListChangeItem:change];
            [change setParentSubContainerID:parent];
            return nil;
        }
        if (![[storage name] isEqual:req[@"expectedTitle"]]) return @"名称已变化，请刷新";
        id change = [save updateList:list];
        if (!change) return @"列表暂不可编辑";
        if ([action isEqual:@"renameList"]) {
            [change setName:req[@"title"]];
        } else if (deletesList(action)) {
            NSString *failure = checkListDeletion(req, list);
            if (failure) return failure;
            id accountChange = [save updateAccount:account];
            if (!accountChange) return @"列表暂不可删除";
            [change removeFromParentWithAccountChangeItem:accountChange];
        } else return @"未知的层级操作";
        return nil;
    }

    if ([[storage valueForKey:@"shouldCategorizeGroceryItems"] boolValue]) return @"系统管理的分区不可编辑";
    NSArray *sections = [store fetchListSectionsForListSectionContext:[list sectionContext] error:&error];
    if (!sections || error) return @"无法读取当前分区";
    if ([action isEqual:@"createSection"]) {
        id context = [[save updateList:list] sectionsContextChangeItem];
        id objectID = newHierarchyID(@"REMCDListSection", req[@"newId"]);
        if (!context || !objectID) return @"分区暂不可创建";
        id change = [save addListSectionWithDisplayName:req[@"title"] toListSectionContextChangeItem:context
                                    listSectionObjectID:objectID];
        if (!change || ![totoroUUID([change remObjectID]) isEqual:req[@"newId"]]) return @"无法确认新分区标识";
        [context setUnsavedSectionIDsOrdering:[[sections valueForKey:@"remObjectID"] arrayByAddingObject:objectID]];
        [context setShouldUpdateSectionsOrdering:YES];
        return nil;
    }
    for (id section in sections) {
        if (![totoroUUID([section remObjectID]) isEqual:req[@"sectionId"]]) continue;
        if (![[[section storage] displayName] isEqual:req[@"expectedTitle"]]) return @"名称已变化，请刷新";
        id change = [save updateListSection:section];
        if (!change) return @"分区暂不可编辑";
        if ([action isEqual:@"renameSection"]) {
            [change setDisplayName:req[@"title"]];
        } else if ([action isEqual:@"deleteSection"]) {
            NSArray *items = [list fetchRemindersAndSubtasksWithError:&error];
            if (!items || error) return @"无法确认分区为空，请先移出事项";
            NSMutableSet *ids = [NSMutableSet set];
            for (id item in items) [ids addObject:totoroUUID([item remObjectID])];
            if (![ids isEqualToSet:[NSSet setWithArray:req[@"itemIDs"]]]) return @"事项已变化，请先移出分区事项";
            [change removeFromList];
        } else return @"未知的层级操作";
        return nil;
    }
    return @"分区已移走或删除";
}

NSString *VolairEditReminderHierarchy(NSDictionary<NSString *, id> *request, NSInteger *status) {
    *status = 409;
    if (!loadReminderKit()) return @"系统暂不支持层级编辑";
    @try {
        REMStore *store = [NSClassFromString(@"REMStore") new];
        NSError *error = nil;
        NSArray *accounts = [store fetchAccountsWithError:&error];
        if (!accounts || error) return @"无法读取提醒事项账户";
        for (id account in accounts) {
            NSArray *lists = [account fetchListsAndSublistsWithError:&error];
            if (!lists || error) return @"无法核对列表位置";
            for (id list in lists) {
                if (![totoroUUID([list remObjectID]) isEqual:request[@"listId"]]) continue;
                if (deletesList(request[@"action"])) {
                    for (id child in lists) {
                        if ([totoroUUID([[child storage] parentListID]) isEqual:request[@"listId"]])
                            return @"列表含有子列表，无法删除";
                    }
                }
                id save = [[NSClassFromString(@"REMSaveRequest") alloc] initWithStore:store];
                if (!save) return @"系统暂不支持层级编辑";
                NSString *failure = stageHierarchyChange(request, store, account, list, save);
                if (failure) return failure;
                *status = 503;
                return [save saveSynchronouslyWithError:&error] && !error ? nil : @"保存结果尚未确认，请刷新";
            }
        }
        return @"列表已失效，请刷新";
    } @catch (NSException *exception) {
        return *status == 503 ? @"保存结果尚未确认，请刷新" : @"系统暂不支持此层级操作";
    }
}

#include "ReminderItems.inc"
