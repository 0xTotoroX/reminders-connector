// [INPUT] Synthetic list and reminder objects with a single unsupported selector.
// [OUTPUT] Assertions for independent image, order and parent reads; no live Apple store.
// [POS] Compiled only by test_native_items.py. See connector/AGENTS.md.
#import "ReminderLayout.m"

@interface TestEntry : NSObject
@property(nonatomic,copy) NSString *broken;
@property(nonatomic,strong) NSUUID *key;
@end
@implementation TestEntry
- (id)remObjectID { return self.key; }
- (id)storage { return self; }
- (BOOL)isGroup { return NO; }
- (id)fetchListWithObjectID:(id)key error:(NSError **)error { return self; }
- (NSArray *)fetchRemindersAndSubtasksWithError:(NSError **)error { return @[self]; }
- (NSOrderedSet *)reminderIDsOrdering {
    if ([self.broken isEqual:@"order"]) fail(@"missing order");
    return [NSOrderedSet orderedSetWithObject:self.key];
}
- (id)parentReminderID {
    if ([self.broken isEqual:@"parents"]) fail(@"missing parent link");
    return nil;
}
- (id)attachmentContext {
    if ([self.broken isEqual:@"images"]) fail(@"missing image context");
    return self;
}
- (NSArray *)imageAttachments { return @[]; }
@end

int main(void) {
    @autoreleasepool {
        TestEntry *row = [TestEntry new];
        row.key = NSUUID.UUID;
        NSString *key = row.key.UUIDString.lowercaseString;
        for (NSString *missing in @[@"order",@"images",@"parents",@"none"]) {
            row.broken = missing;
            NSDictionary *state = taskProjection((id)row,key,NULL,NULL);
            if (!state) return 1;
            if ([state[@"images"][key] isEqual:@[]] == [missing isEqual:@"images"]) return 2;
            if ([state[@"parents"][key] isEqual:@""] == [missing isEqual:@"parents"]) return 3;
            if ([state[@"order"] isEqual:@[key]] == [missing isEqual:@"order"]) return 4;
            if ([missing isEqual:@"parents"] && state[@"version"]) return 5;
        }
    }
    return 0;
}
