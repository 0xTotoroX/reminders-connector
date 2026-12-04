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

NSData *VolairReadReminderLayout(void) {
    static dispatch_once_t once;
    static void *framework;
    dispatch_once(&once, ^{
        framework = dlopen("/System/Library/PrivateFrameworks/ReminderKit.framework/ReminderKit", RTLD_LAZY | RTLD_LOCAL);
    });
    if (framework == NULL) return nil;
    @try {
        return [NSJSONSerialization dataWithJSONObject:totoroReadHierarchy(NO) options:0 error:NULL];
    } @catch (NSException *exception) {
        return nil;
    }
}
