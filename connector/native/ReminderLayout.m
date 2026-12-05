// [INPUT]: The connector's Reminders authorization and optional ReminderKit.
// [OUTPUT]: Read-time list structure and ordering without opening the reminders database.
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
