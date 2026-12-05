// [INPUT]: The signed connector's authorized Reminders context.
// [OUTPUT]: JSON layout data, or nil when this macOS has no usable layout API.
// [POS]: Objective-C bridge imported by the Swift connector worker.
// [PROTOCOL]: Keep connector/AGENTS.md in sync.
#import <Foundation/Foundation.h>

NSData *_Nullable VolairReadReminderLayout(void);
// Removes the section object only after confirming the parent and unchanged list roster.
BOOL VolairRemoveEmptySection(NSString *_Nonnull listID, NSString *_Nonnull sectionID,
                              NSArray<NSString *> *_Nonnull itemIDs);
