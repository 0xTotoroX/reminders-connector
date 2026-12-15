// [INPUT] Only EventKit-authorized list and reminder IDs. Called inside a disposable worker.
// [OUTPUT] Optional attachment, parent and order projections, checked writes and fresh readback.
// [POS] Included by ReminderLayout.m to share the dynamic framework loader and UUID conversion.
// [PROTOCOL] Keep connector/AGENTS.md in sync.
#import <CommonCrypto/CommonDigest.h>
#import <ImageIO/ImageIO.h>

@interface REMStore (NativeTaskLists)
- (id)fetchListWithObjectID:(id)key error:(NSError **)error;
@end
@interface NSObject (NativeTasks)
- (id)updateReminder:(id)item;
- (id)attachmentContext;
- (NSArray *)imageAttachments;
- (id)addImageAttachmentWithData:(NSData *)data uti:(NSString *)uti width:(NSUInteger)w height:(NSUInteger)h;
- (void)removeAttachment:(id)attachment;
- (id)parentReminderID;
- (id)subtaskContext;
- (void)removeFromParentReminder;
- (void)addReminderChangeItem:(id)item;
- (void)insertReminderChangeItem:(id)item beforeReminderChangeItem:(id)anchor;
- (void)insertReminderChangeItem:(id)item afterReminderChangeItem:(id)anchor;
@end

static NSString *taskVersion(NSDictionary *parents, NSArray *order) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:@[parents,order] options:NSJSONWritingSortedKeys error:NULL];
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256(data.bytes, (CC_LONG)data.length, digest);
    return [[NSData dataWithBytes:digest length:sizeof digest] base64EncodedStringWithOptions:0];
}

static NSString *imageKey(id image) { return totoroUUID([image valueForKey:@"objectID"]); }

static NSDictionary *readImages(NSDictionary *items) {
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    for (NSString *key in items) {
        @try {
            NSArray *images = [[items[key] attachmentContext] imageAttachments];
            if (!images) continue;
            NSMutableOrderedSet *keys = [NSMutableOrderedSet orderedSet];
            for (id image in images) {
                NSString *iid = imageKey(image);
                if (iid) [keys addObject:iid];
            }
            if (images.count == keys.count) result[key] = keys.array;
        } @catch (NSException *e) { /* One unreadable reminder must not hide the others. */ }
    }
    return result;
}

static NSDictionary *readParents(NSDictionary *items) {
    NSMutableDictionary *parents = [NSMutableDictionary dictionary];
    for (NSString *key in items) {
        id parent = [[items[key] storage] parentReminderID];
        NSString *pid = parent ? totoroUUID(parent) : @"";
        if (!pid || (parent && !items[pid])) return nil;
        parents[key] = pid;
    }
    for (NSString *key in parents) {
        NSString *pid = parents[key];
        if (pid.length && [parents[pid] length]) return nil;
    }
    return parents;
}

static NSDictionary *taskProjection(REMStore *store, NSString *lid, id *nativeList, NSDictionary **byID) {
    NSError *error = nil;
    id list = [store fetchListWithObjectID:newHierarchyID(@"REMCDList", lid) error:&error];
    if (!list || error || ![totoroUUID([list remObjectID]) isEqual:lid] || [[list storage] isGroup]) return nil;
    NSArray *all = [list fetchRemindersAndSubtasksWithError:&error];
    if (!all || error) return nil;
    NSMutableDictionary *items = [NSMutableDictionary dictionary];
    for (id item in all) {
        NSString *key = totoroUUID([item remObjectID]);
        if (!key || items[key]) return nil;
        items[key] = item;
    }
    if (nativeList) *nativeList = list;
    if (byID) *byID = items;
    NSMutableDictionary *result = [NSMutableDictionary dictionary];
    @try {
        result[@"images"] = readImages(items);
        Class edit = NSClassFromString(@"REMReminderAttachmentContextChangeItem");
        result[@"canAdd"] = @([edit instancesRespondToSelector:@selector(addImageAttachmentWithData:uti:width:height:)]);
        result[@"canRemove"] = @([edit instancesRespondToSelector:@selector(removeAttachment:)]);
    } @catch (NSException *e) {}
    @try {
        result[@"parents"] = readParents(items);
    } @catch (NSException *e) {}
    @try {
        NSOrderedSet *raw = [list reminderIDsOrdering];
        if ([raw isKindOfClass:NSOrderedSet.class]) {
            NSMutableOrderedSet *sequence = [NSMutableOrderedSet orderedSet];
            for (NSString *key in totoroOrderedIDs(raw)) if (items[key]) [sequence addObject:key];
            for (id item in all) [sequence addObject:totoroUUID([item remObjectID])];
            result[@"order"] = sequence.array;
        }
    } @catch (NSException *e) {}
    if (result[@"parents"]) {
        result[@"version"] = taskVersion(result[@"parents"],result[@"order"] ?: @[]);
        Class sub = NSClassFromString(@"REMReminderSubtaskContextChangeItem");
        Class root = NSClassFromString(@"REMListChangeItem");
        result[@"canParent"] = ([sub instancesRespondToSelector:@selector(addReminderChangeItem:)]
            && [root instancesRespondToSelector:@selector(addReminderChangeItem:)]
            && [NSClassFromString(@"REMReminderChangeItem") instancesRespondToSelector:@selector(removeFromParentReminder)]) ? @YES : @NO;
        result[@"canMove"] = (result[@"order"] &&
            [root instancesRespondToSelector:@selector(insertReminderChangeItem:beforeReminderChangeItem:)] &&
            [root instancesRespondToSelector:@selector(insertReminderChangeItem:afterReminderChangeItem:)]) ? @YES : @NO;
    }
    return result;
}

static NSDictionary *nativeFailure(NSInteger status, NSString *reason) {
    return @{@"status":@(status),@"error":reason};
}

static NSDictionary *getImage(id item, NSString *iid, BOOL original) {
    for (id image in [[item attachmentContext] imageAttachments]) {
        if (![imageKey(image) isEqual:iid]) continue;
        NSURL *url = [image valueForKey:@"fileURL"];
        NSNumber *size = nil;
        if (!url.isFileURL || ![url getResourceValue:&size forKey:NSURLFileSizeKey error:NULL] ||
            size.unsignedLongLongValue > 32*1024*1024)
            return nativeFailure(409,@"原图尚未下载或超过 32 MB，请在提醒事项中查看");
        NSError *failure = nil;
        BOOL scoped = [url startAccessingSecurityScopedResource];
        NSData *bytes = [NSData dataWithContentsOfURL:url options:0 error:&failure];
        if (scoped) [url stopAccessingSecurityScopedResource];
        if (!bytes.length) return nativeFailure(409,[NSString stringWithFormat:@"图片暂不可读，请在提醒事项中下载后重试（%ld）",(long)failure.code]);
        CGImageSourceRef source = CGImageSourceCreateWithData((__bridge CFDataRef)bytes,NULL);
        if (!source) return nativeFailure(409,@"图片无法解码");
        NSString *type = (__bridge NSString *)CGImageSourceGetType(source);
        NSDictionary *types = @{@"public.png":@"image/png",@"public.jpeg":@"image/jpeg",@"com.compuserve.gif":@"image/gif",
                                @"public.heic":@"image/heic",@"public.tiff":@"image/tiff",@"org.webmproject.webp":@"image/webp"};
        NSString *mime = type ? types[type] : nil;
        if (!original || !mime) {
            NSDictionary *opt = @{(__bridge id)kCGImageSourceCreateThumbnailFromImageAlways:@YES,
                                  (__bridge id)kCGImageSourceCreateThumbnailWithTransform:@YES,
                                  (__bridge id)kCGImageSourceThumbnailMaxPixelSize:@(original ? 2048 : 480)};
            CGImageRef img = CGImageSourceCreateThumbnailAtIndex(source,0,(__bridge CFDictionaryRef)opt);
            NSMutableData *out = [NSMutableData data];
            CGImageDestinationRef dest = CGImageDestinationCreateWithData((__bridge CFMutableDataRef)out,CFSTR("public.png"),1,NULL);
            if (dest && img) CGImageDestinationAddImage(dest,img,NULL);
            bytes = dest && img && CGImageDestinationFinalize(dest) ? out : nil;
            if (dest) CFRelease(dest);
            if (img) CGImageRelease(img);
            mime = @"image/png";
        }
        CFRelease(source);
        if (!bytes.length) return nativeFailure(409,@"无法生成预览");
        return @{@"imageId":iid,@"mime":mime,@"data":[bytes base64EncodedStringWithOptions:0]};
    }
    return nativeFailure(409,@"图片已变化，请刷新");
}

static BOOL stageImage(id edit, NSString *encoded) {
    NSData *bytes = [[NSData alloc] initWithBase64EncodedString:encoded options:0];
    if (!bytes.length || bytes.length>8*1024*1024) return NO;
    CGImageSourceRef source = CGImageSourceCreateWithData((__bridge CFDataRef)bytes,NULL);
    if (!source) return NO;
    NSString *type = [(__bridge NSString *)CGImageSourceGetType(source) copy];
    NSDictionary *props = CFBridgingRelease(CGImageSourceCopyPropertiesAtIndex(source,0,NULL));
    NSUInteger w = [props[(__bridge id)kCGImagePropertyPixelWidth] unsignedIntegerValue];
    NSUInteger h = [props[(__bridge id)kCGImagePropertyPixelHeight] unsignedIntegerValue];
    BOOL ok = type && [@[@"public.png",@"public.jpeg",@"public.heic",@"com.compuserve.gif",@"public.tiff",@"org.webmproject.webp"] containsObject:type]
        && w>0 && h>0 && w<=20000 && h<=20000 && w*h<=50000000 && CGImageSourceGetStatusAtIndex(source,0)==kCGImageStatusComplete;
    CFRelease(source);
    return ok && [[edit attachmentContext] addImageAttachmentWithData:bytes uti:type width:w height:h] != nil;
}

static BOOL positionOK(NSDictionary *state, NSString *key, NSString *anchor, BOOL after) {
    NSDictionary *parents = state[@"parents"];
    if (!parents[key] || ![parents[key] isEqual:parents[anchor]]) return NO;
    NSMutableArray *siblings = [NSMutableArray array];
    for (NSString *rid in state[@"order"]) if ([parents[rid] isEqual:parents[key]]) [siblings addObject:rid];
    NSUInteger i = [siblings indexOfObject:key], a = [siblings indexOfObject:anchor];
    return i!=NSNotFound && a!=NSNotFound && (after ? a+1==i : i+1==a);
}

static NSDictionary *changeTasks(REMStore *store, NSDictionary *request) {
    NSString *lid = request[@"listId"], *key = request[@"id"], *op = request[@"action"];
    id list = nil;
    NSDictionary *items = nil;
    NSDictionary *before = taskProjection(store,lid,&list,&items);
    id item = items[key];
    NSDictionary *stale = nativeFailure(409,@"待办、图片或顺序已变化，请刷新后重试");
    if (!item) return stale;
    NSString *iid = request[@"imageId"];
    if ([op isEqual:@"image"]) return getImage(item,iid,[request[@"original"] boolValue]);
    id save = [[NSClassFromString(@"REMSaveRequest") alloc] initWithStore:store];
    id edit = [save updateReminder:item];
    if (!edit) return stale;
    BOOL adding = [op isEqual:@"addImage"], removing = [op isEqual:@"removeImage"], moving = [op isEqual:@"move"];
    NSArray *prior = before[@"images"][key];
    NSDictionary *parents = before[@"parents"];
    NSString *anchor = request[@"anchorId"], *pid = request[@"parentId"] ?: @"";
    BOOL after = [request[@"after"] boolValue];
    if (adding || removing) {
        if (![prior isEqual:request[@"expectedImages"]]) return stale;
        if (adding) {
            if (![before[@"canAdd"] boolValue] || !stageImage(edit,request[@"data"]))
                return nativeFailure(400,@"图片不可用，请选择不超过 8 MB 的有效图片");
        } else {
            if (![before[@"canRemove"] boolValue] || ![prior containsObject:iid]) return stale;
            id context = [edit attachmentContext], found = nil;
            for (id img in [context imageAttachments]) if ([imageKey(img) isEqual:iid]) found = img;
            if (!found) return stale;
            [context removeAttachment:found];
        }
    } else {
        if (![before[@"version"] isEqual:request[@"expectedVersion"]] || !parents[key]) return stale;
        if (moving) {
            if (![before[@"canMove"] boolValue] || !items[anchor] || [anchor isEqual:key] ||
                ![parents[key] isEqual:parents[anchor]]) return stale;
            pid = parents[key];
        } else if (![op isEqual:@"parent"] || ![before[@"canParent"] boolValue] ||
                   [key isEqual:pid] || (pid.length && (![parents[pid] isEqual:@""] || [parents.allValues containsObject:key]))) {
            return stale;
        }
        if (!moving && [parents[key] isEqual:pid]) return @{@"list":before,@"verified":@YES};
        id container = pid.length ? [[save updateReminder:items[pid]] subtaskContext] : [save updateList:list];
        if (!container) return stale;
        if (!moving) {
            if (!pid.length) [edit removeFromParentReminder];
            [container addReminderChangeItem:edit];
        } else {
            id sibling = [save updateReminder:items[anchor]];
            if (!sibling) return stale;
            if (after) [container insertReminderChangeItem:edit afterReminderChangeItem:sibling];
            else [container insertReminderChangeItem:edit beforeReminderChangeItem:sibling];
        }
    }
    NSError *error = nil;
    NSDictionary *uncertain = nativeFailure(503,@"未确认写入结果，请先刷新核对");
    if (![save saveSynchronouslyWithError:&error] || error) return uncertain;
    NSDictionary *fresh = taskProjection([NSClassFromString(@"REMStore") new],lid,NULL,NULL);
    if (!fresh) return uncertain;
    if (adding || removing) {
        NSArray *now = fresh[@"images"][key];
        if (!now) return uncertain;
        NSMutableSet *wanted = [NSMutableSet setWithArray:prior];
        if (removing) [wanted removeObject:iid];
        NSSet *observed = [NSSet setWithArray:now];
        if (![wanted isSubsetOfSet:observed] || observed.count!=wanted.count+(adding ? 1 : 0)) return uncertain;
    } else if (![fresh[@"parents"][key] isEqual:pid] || (moving && !positionOK(fresh,key,anchor,after))) {
        return uncertain;
    }
    return @{@"verified":@YES,@"list":fresh};
}

NSDictionary *ConnectorNativeItems(NSDictionary *request) {
    NSDictionary *unavailable = nativeFailure(503,@"当前系统暂不支持此操作");
    if (!loadReminderKit()) return unavailable;
    @try {
        REMStore *store = [NSClassFromString(@"REMStore") new];
        if (!store) return unavailable;
        if (![request[@"action"] isEqual:@"read"]) return changeTasks(store,request);
        NSMutableDictionary *lists = [NSMutableDictionary dictionary];
        for (NSString *lid in request[@"listIds"]) {
            @try { lists[lid] = taskProjection(store,lid,NULL,NULL); }
            @catch (NSException *exception) { /* Other lists stay available. */ }
        }
        return @{@"lists":lists};
    } @catch (NSException *exception) { return unavailable; }
}
