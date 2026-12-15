// [INPUT]: The signed connector's authorized Reminders context.
// [OUTPUT]: JSON layout data, or nil when this macOS has no usable layout API.
// [POS]: Objective-C bridge imported by the Swift connector worker.
// [PROTOCOL]: Keep connector/AGENTS.md in sync.
#import <Foundation/Foundation.h>

NSData *_Nullable VolairReadReminderLayout(void);
// Removes the section object only after confirming the parent and unchanged list roster.
BOOL VolairRemoveEmptySection(NSString *_Nonnull listID, NSString *_Nonnull sectionID,
                              NSArray<NSString *> *_Nonnull itemIDs);

// Removes only the identified empty iCloud group and verifies absence in a fresh store.
NSString *_Nullable VolairPruneEmptyGroup(NSString *_Nonnull groupID, NSString *_Nonnull expectedTitle,
                                        NSInteger *_Nonnull status);

NSArray<NSDictionary *> *_Nullable VolairReadEditLists(NSArray<NSString *> *_Nonnull identifiers,
                                                       BOOL withSections, NSString *_Nullable groupID);

// Performs one checked group/list/section change. Returns a display-safe error or nil after saving.
NSString *_Nullable VolairEditReminderHierarchy(NSDictionary<NSString *, id> *_Nonnull request,
                                               NSInteger *_Nonnull status);

// Optional native task metadata and checked operations, independent of ordinary EventKit requests.
NSDictionary<NSString *, id> *_Nonnull ConnectorNativeItems(NSDictionary<NSString *, id> *_Nonnull request);
