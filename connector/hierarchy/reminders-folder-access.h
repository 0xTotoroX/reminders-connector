// [INPUT] 用户在系统选择器选中的 Apple 提醒事项 Stores 目录。
// [OUTPUT] 仅授权同一签名助手跨进程只读访问该目录的本机书签。
// [POS] 分区只读助手的目录授权，独立于 EventKit 事项权限。
// [PROTOCOL] 变更时检查 connector/AGENTS.md。

#include <pwd.h>
#include <string.h>
#include <unistd.h>

static NSURL *remindersStoresURL(void) {
    struct passwd *user = getpwuid(getuid());
    if (!user || !user->pw_dir) fail(@"Could not determine the current user's home directory");
    NSString *home = [[NSFileManager defaultManager]
        stringWithFileSystemRepresentation:user->pw_dir length:strlen(user->pw_dir)];
    return [NSURL fileURLWithPath:[home stringByAppendingPathComponent:
        @"Library/Group Containers/group.com.apple.reminders/Container_v1/Stores"] isDirectory:YES];
}

static BOOL isRemindersStoresURL(NSURL *candidate) {
    return candidate.isFileURL && [candidate.URLByStandardizingPath.path
        isEqualToString:remindersStoresURL().URLByStandardizingPath.path];
}

static NSURL *remindersBookmarkURL(void) {
    NSURL *support = [[[NSFileManager defaultManager] URLsForDirectory:NSApplicationSupportDirectory
        inDomains:NSUserDomainMask] firstObject];
    return [support URLByAppendingPathComponent:@"reminders-stores-readonly.bookmark" isDirectory:NO];
}

static NSURL *beginRemindersStoresAccess(void) {
    NSData *bookmark = [NSData dataWithContentsOfURL:remindersBookmarkURL()];
    if (!bookmark) return nil;
    BOOL stale = NO;
    NSURL *folder = [NSURL URLByResolvingBookmarkData:bookmark
        options:NSURLBookmarkResolutionWithSecurityScope | NSURLBookmarkResolutionWithoutUI
        relativeToURL:nil bookmarkDataIsStale:&stale error:NULL];
    if (stale || !isRemindersStoresURL(folder) || ![folder startAccessingSecurityScopedResource]) {
        return nil;
    }
    return folder;
}

@interface RemindersFolderSelection : NSObject <NSOpenSavePanelDelegate>
@end

@implementation RemindersFolderSelection
- (BOOL)panel:(id)sender validateURL:(NSURL *)url error:(NSError **)error {
    if (isRemindersStoresURL(url)) return YES;
    if (error) *error = [NSError errorWithDomain:@"app.volair.reminders-sections"
        code:1 userInfo:@{NSLocalizedDescriptionKey: @"请选择提醒事项的 Stores 目录。"}];
    return NO;
}
@end

static BOOL authorizeRemindersStores(void) {
    NSURL *current = beginRemindersStoresAccess();
    if (current) {
        NSArray *files = [[NSFileManager defaultManager] contentsOfDirectoryAtURL:current
            includingPropertiesForKeys:nil options:0 error:NULL];
        [current stopAccessingSecurityScopedResource];
        if (files) return YES;
    }

    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.title = @"选择提醒事项分区目录";
    panel.message = @"仅用于只读同步分区归属。取消后仍可同步待办事项。";
    panel.prompt = @"允许读取";
    panel.canChooseFiles = NO;
    panel.canChooseDirectories = YES;
    panel.canCreateDirectories = NO;
    panel.allowsMultipleSelection = NO;
    panel.directoryURL = remindersStoresURL();
    __attribute__((objc_precise_lifetime)) RemindersFolderSelection *selection = [RemindersFolderSelection new];
    panel.delegate = selection;
    [NSApp activate];
    NSModalResponse response = [panel runModal];
    panel.delegate = nil;
    if (response != NSModalResponseOK) return NO;
    NSURL *chosen = panel.URL;
    if (!isRemindersStoresURL(chosen)) return NO;

    NSError *error = nil;
    NSData *bookmark = [chosen bookmarkDataWithOptions:NSURLBookmarkCreationWithSecurityScope |
        NSURLBookmarkCreationSecurityScopeAllowOnlyReadAccess includingResourceValuesForKeys:nil
        relativeToURL:nil error:&error];
    if (!bookmark) fail(error.localizedDescription ?: @"Could not create the Reminders folder bookmark");
    NSURL *file = remindersBookmarkURL();
    if (![[NSFileManager defaultManager] createDirectoryAtURL:file.URLByDeletingLastPathComponent
        withIntermediateDirectories:YES attributes:nil error:&error] ||
        ![bookmark writeToURL:file options:NSDataWritingAtomic error:&error]) {
        fail(error.localizedDescription ?: @"Could not save the Reminders folder bookmark");
    }
    return YES;
}
