// [INPUT] Private, bounded JSON requests from the independent connector and EventKit authorization.
// [OUTPUT] Native reminder snapshots and field-level mutations with readback.
// [POS] Single Apple Reminders adapter for both Volair and Palboo.
// [PROTOCOL] Keep connector/AGENTS.md in sync.
import AppKit
@preconcurrency import EventKit
import Foundation

private struct StoreError: LocalizedError {
    let code: Int
    let message: String
    var errorDescription: String? { message }
}

@MainActor
private final class ReminderStore {
    private let store = EKEventStore()
    private var authorized: Bool { EKEventStore.authorizationStatus(for: .reminder) == .fullAccess }

    func handle(_ request: [String: Any]) async throws -> [String: Any] {
        let operation = request["op"] as? String ?? ""
        if operation == "authorize" {
            if !authorized { _ = try await store.requestFullAccessToReminders() }
            return ["authorized": authorized]
        }
        if operation == "status" { return ["authorized": authorized] }
        guard authorized else { throw StoreError(code: 403, message: "请为提醒事项连接器授予完整访问权限") }
        store.reset()
        switch operation {
        case "native-items":
            return try nativeItems(request["input"] as? [String: Any] ?? [:])
        case "snapshot":
            return try await snapshot(
                request["calendarID"] as? String,
                includeLayout: request["includeLayout"] as? Bool == true
            )
        case "hierarchy-layout":
            guard let ids = request["listIDs"] as? [String],
                let lists = VolairReadEditLists(ids, request["sections"] as? Bool == true,
                                                request["groupId"] as? String)
            else { throw StoreError(code: 503, message: "无法读取实时列表层级") }
            let selected = calendars().filter { ids.contains($0.calendarIdentifier.lowercased()) }
            return ["calendars": selected.map(calendarInfo), "lists": lists]
        case "hierarchy-write":
            let parent = try calendar(request["calendarID"] as? String)
            guard parent.refresh(), parent.allowsContentModifications,
                parent.calendarIdentifier.lowercased() == request["listId"] as? String
            else { throw StoreError(code: 409, message: "列表已失效或只读") }
            var status = 409
            if let failure = VolairEditReminderHierarchy(request, &status) {
                throw StoreError(code: status, message: failure)
            }
            return [:]
        case "prune-empty-section":
            guard let calendarID = request["calendarID"] as? String,
                let calendar = store.calendar(withIdentifier: calendarID), calendar.allowsContentModifications,
                let sectionID = request["sectionID"] as? String, UUID(uuidString: sectionID) != nil,
                let ids = request["itemIDs"] as? [String],
                VolairRemoveEmptySection(calendarID, sectionID, ids)
            else { throw StoreError(code: 409, message: "分区已变化或暂不可清理") }
            return ["removedSection": sectionID]
        case "prune-empty-group":
            guard let groupID = request["groupId"] as? String, let uuid = UUID(uuidString: groupID),
                let title = request["expectedTitle"] as? String
            else { throw StoreError(code: 400, message: "群组标识或名称无效") }
            let identifier = uuid.uuidString.lowercased()
            var status = 409
            if let failure = VolairPruneEmptyGroup(identifier, title, &status) {
                throw StoreError(code: status, message: failure)
            }
            return ["id": identifier]
        case "calendars":
            return ["calendars": calendars().map(calendarInfo)]
        case "write":
            return try await write(request)
        case "list-create":
            return try createList(request)
        case "remove", "remove-checked":
            let id = request["id"] as? String
            let item = try existing(id)
            if operation == "remove-checked" {
                guard request["calendarID"] is String,
                    let identity = request["identity"] as? [String: Any],
                    Set(identity.keys) == ["externalId", "marker"],
                    let expected = request["expected"] as? [String: Any],
                    Set(expected.keys) == ["title", "notes", "completed"]
                else { throw StoreError(code: 400, message: "缺少删除所需的提醒事项快照") }
                try validateBaseline(item, request: request, proposed: [:])
            }
            guard item.calendar.allowsContentModifications, !item.hasRecurrenceRules else {
                throw StoreError(code: 409, message: "只读列表或重复提醒无法删除")
            }
            try store.remove(item, commit: true)
            return ["id": item.calendarItemIdentifier, "deleted": true]
        default:
            throw StoreError(code: 400, message: "未知提醒事项操作")
        }
    }

    private func nativeItems(_ input: [String: Any]) throws -> [String: Any] {
        let invalid = StoreError(code: 400, message: "原生事项参数无效")
        let stale = StoreError(code: 409, message: "目标已变化或只读，请刷新后重试")
        guard let action = input["action"] as? String else { throw invalid }
        var command: [String: Any] = ["action": action]
        let available = Set(calendars().map { $0.calendarIdentifier.lowercased() })
        if action == "read" {
            guard let ids = input["listIds"] as? [String], ids.count <= 256 else { throw invalid }
            command["listIds"] = Array(Set(ids.map { $0.lowercased() }).intersection(available))
        } else {
            guard let rawList = input["listId"] as? String, let listID = UUID(uuidString: rawList),
                available.contains(listID.uuidString.lowercased()) else { throw stale }
            command["listId"] = listID.uuidString.lowercased()
            func item(_ key: String) throws -> String {
                guard let value = input[key] as? String, let id = UUID(uuidString: value) else { throw invalid }
                let row = try existing(id.uuidString)
                guard row.calendar.calendarIdentifier.lowercased() == listID.uuidString.lowercased(),
                    row.calendarItemIdentifier.lowercased() == id.uuidString.lowercased(),
                    action == "image" || (row.calendar.allowsContentModifications && !row.hasRecurrenceRules && !row.isCompleted)
                else { throw stale }
                return id.uuidString.lowercased()
            }
            command["id"] = try item("id")
            if action == "image" || action == "removeImage" {
                guard let raw = input["imageId"] as? String, let key = UUID(uuidString: raw) else { throw invalid }
                command["imageId"] = key.uuidString.lowercased()
            }
            switch action {
            case "image": command["original"] = input["original"] as? Bool == true
            case "addImage", "removeImage":
                guard let ids = input["expectedImages"] as? [String], ids.count <= 2048 else { throw invalid }
                command["expectedImages"] = ids
                if action == "addImage" {
                    guard let data = input["data"] as? String, !data.isEmpty, data.utf8.count <= 11_184_812 else { throw invalid }
                    command["data"] = data
                }
            case "move", "parent":
                guard let version = input["expectedVersion"] as? String, !version.isEmpty else { throw invalid }
                command["expectedVersion"] = version
                if action == "move" {
                    command["anchorId"] = try item("anchorId")
                    guard let after = input["after"] as? Bool else { throw invalid }
                    command["after"] = after
                } else {
                    guard input["parentId"] is String else { throw invalid }
                    command["parentId"] = input["parentId"] as? String == "" ? "" : try item("parentId")
                }
            default: throw invalid
            }
        }
        let response = ConnectorNativeItems(command)
        if let status = response["status"] as? Int {
            throw StoreError(code: status, message: response["error"] as? String ?? "请刷新后重试")
        }
        return response
    }

    private func calendars() -> [EKCalendar] { store.calendars(for: .reminder) }

    private func calendarInfo(_ value: EKCalendar) -> [String: Any] {
        [
            "id": value.calendarIdentifier, "title": value.title,
            "source": value.source?.sourceIdentifier ?? "", "sourceTitle": value.source?.title ?? "",
            "writable": value.allowsContentModifications,
        ]
    }

    private func calendar(_ id: String?) throws -> EKCalendar {
        guard let id, let found = store.calendar(withIdentifier: id), found.allowedEntityTypes.contains(.reminder) else {
            throw StoreError(code: 404, message: "提醒事项列表已失效")
        }
        return found
    }

    private func existing(_ id: String?) throws -> EKReminder {
        guard let id, let item = store.calendarItem(withIdentifier: id) as? EKReminder, item.refresh(),
            let list = item.calendar, list.refresh()
        else { throw StoreError(code: 404, message: "提醒事项已失效，请重新读取") }
        return item
    }

    private func fetch(_ selected: [EKCalendar]?) async throws -> [EKReminder] {
        let predicate = store.predicateForReminders(in: selected)
        return try await withCheckedThrowingContinuation { resume in
            store.fetchReminders(matching: predicate) { items in
                if let items { resume.resume(returning: items) }
                else { resume.resume(throwing: StoreError(code: 503, message: "系统暂未返回提醒事项")) }
            }
        }
    }

    private func scope(_ value: [EKCalendar], _ id: String?) -> [String: Bool] {
        Dictionary(
            value.filter { id == nil || $0.calendarIdentifier == id }.map {
                ($0.calendarIdentifier, $0.allowsContentModifications)
            }, uniquingKeysWith: { first, _ in first })
    }

    private func snapshot(_ id: String?, includeLayout: Bool) async throws -> [String: Any] {
        let observed = scope(calendars(), id)
        let selected = try id.map { [try calendar($0)] }
        let items = try await fetch(selected)
        let refreshed = calendars()
        guard authorized, observed == scope(refreshed, id),
            items.allSatisfy({ item in
                guard let calendar = item.calendar else { return false }
                return observed[calendar.calendarIdentifier] == calendar.allowsContentModifications
            })
        else { throw StoreError(code: 503, message: "读取期间列表或权限已变化，请重新读取") }
        var result: [String: Any] = ["calendars": refreshed.map(calendarInfo), "reminders": items.map(record)]
        if includeLayout, let data = VolairReadReminderLayout(),
            let layout = try? JSONSerialization.jsonObject(with: data)
        {
            result["layout"] = layout
        }
        return result
    }

    private func record(_ item: EKReminder) -> [String: Any] {
        var due: [String: Any]?
        if let parts = item.dueDateComponents, let year = parts.year, let month = parts.month, let day = parts.day {
            due = ["year": year, "month": month, "day": day]
            due?["hour"] = parts.hour
            due?["minute"] = parts.minute
            due?["timeZone"] = parts.timeZone?.identifier
        }
        let url = item.url?.absoluteString
        let marker = url.flatMap { value -> String? in
            ["palboo://task/", "codexbuddy://task/"].contains { value.hasPrefix($0) && value.count > $0.count }
                ? value : nil
        }
        var fields: [String: Any] = [
            "title": item.title ?? "", "notes": item.notes ?? "", "priority": item.priority,
            "completed": item.isCompleted, "column": "todo", "due": (due as Any?) ?? NSNull(),
        ]
        fields["parentId"] = NSNull()
        let external = item.calendarItemExternalIdentifier.flatMap { $0.isEmpty ? nil : $0 }
        return [
            "id": item.calendarItemIdentifier, "calendarId": item.calendar.calendarIdentifier,
            "readOnly": !item.calendar.allowsContentModifications, "recurring": item.hasRecurrenceRules,
            "externalId": (external as Any?) ?? NSNull(),
            "marker": (marker as Any?) ?? NSNull(), "url": (url as Any?) ?? NSNull(), "fields": fields,
        ]
    }

    private func createList(_ request: [String: Any]) throws -> [String: Any] {
        let name = try title(request["title"])
        guard let sourceID = request["source"] as? String, let source = store.source(withIdentifier: sourceID) else {
            throw StoreError(code: 404, message: "提醒事项账户已失效")
        }
        let found = calendars().filter { $0.source?.sourceIdentifier == sourceID && $0.title.caseInsensitiveCompare(name) == .orderedSame }
        if let list = found.first {
            guard found.count == 1 && list.allowsContentModifications else {
                throw StoreError(code: 409, message: "同名列表不唯一或不可写")
            }
            return calendarInfo(list)
        }
        let list = EKCalendar(for: .reminder, eventStore: store)
        list.source = source
        list.title = name
        try store.saveCalendar(list, commit: true)
        return calendarInfo(list)
    }

    private func title(_ value: Any?) throws -> String {
        guard let title = value as? String, !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty,
            title.utf8.count <= 4096
        else { throw StoreError(code: 400, message: "请填写标题，最多 4096 字节") }
        return title
    }

    private func validateBaseline(_ item: EKReminder, request: [String: Any], proposed: [String: Any]) throws {
        if let calendarID = request["calendarID"] as? String, item.calendar.calendarIdentifier != calendarID {
            throw StoreError(code: 409, message: "提醒事项已移到另一列表")
        }
        let current = record(item)
        if let identity = request["identity"] as? [String: Any],
            !identity.allSatisfy({ (current[$0.key] as? NSObject)?.isEqual($0.value) == true })
        { throw StoreError(code: 409, message: "提醒事项身份已变化，请重新同步") }
        if let before = request["expected"] as? [String: Any], let actual = current["fields"] as? [String: Any],
            !before.allSatisfy({ key, value in
                (actual[key] as? NSObject)?.isEqual(value) == true
                    || (proposed[key] != nil && (actual[key] as? NSObject)?.isEqual(proposed[key]) == true
                        && request["strict"] as? Bool != true)
            })
        { throw StoreError(code: 409, message: "事项已被其他客户端修改，请重新读取") }
    }

    private func write(_ request: [String: Any]) async throws -> [String: Any] {
        guard let fields = request["fields"] as? [String: Any], !fields.isEmpty || request["moveTo"] is String,
            Set(fields.keys).isSubset(of: ["title", "notes", "completed", "priority", "due", "url"])
        else { throw StoreError(code: 400, message: "未提供有效的编辑字段") }

        let item: EKReminder
        let id = request["id"] as? String
        if let id {
            item = try existing(id)
            try validateBaseline(item, request: request, proposed: fields)
        } else {
            let list = try calendar(request["calendarID"] as? String)
            _ = try title(fields["title"])
            let marker = request["createMarker"] as? String
            if let marker {
                let previousPrefix = marker.replacingOccurrences(of: "palboo://task/", with: "codexbuddy://task/", range: marker.startIndex..<marker.endIndex)
                let matches = try await fetch(nil).filter {
                    [marker, previousPrefix].contains($0.url?.absoluteString ?? "")
                }
                guard matches.count < 2 else { throw StoreError(code: 409, message: "存在重复的创建标记") }
                if let previous = matches.first {
                    guard previous.calendar.calendarIdentifier == list.calendarIdentifier else {
                        throw StoreError(code: 409, message: "原事项已移到其他列表")
                    }
                    return record(previous)
                }
            }
            item = EKReminder(eventStore: store)
            item.calendar = list
            if let marker { item.url = URL(string: marker) }
        }
        guard (id == nil || !item.hasRecurrenceRules), item.calendar.allowsContentModifications else {
            throw StoreError(code: 409, message: "只读列表或重复提醒无法写入")
        }
        if let target = request["moveTo"] as? String {
            let destination = try calendar(target)
            guard destination.refresh(), destination.allowsContentModifications else {
                throw StoreError(code: 409, message: "目标列表不可写")
            }
            item.calendar = destination
        }
        try apply(fields, to: item)
        guard authorized else { throw StoreError(code: 403, message: "提醒事项权限已变化") }
        try store.save(item, commit: true)
        let savedID = item.calendarItemIdentifier
        store.reset()
        let saved = try existing(savedID)
        let readback = record(saved)
        let observed = readback["fields"] as? [String: Any] ?? [:]
        guard ["title", "notes", "completed"].allSatisfy({ key in
            fields[key] == nil || (observed[key] as? NSObject)?.isEqual(fields[key]) == true
        }) else { throw StoreError(code: 503, message: "保存后内容未能确认，请重新读取") }
        return readback
    }

    private func apply(_ fields: [String: Any], to item: EKReminder) throws {
        if let value = fields["title"] { item.title = try title(value) }
        if let value = fields["notes"] {
            guard let notes = value as? String, notes.utf8.count <= 32000 else {
                throw StoreError(code: 400, message: "备注无效或过长")
            }
            item.notes = notes
        }
        if let value = fields["completed"] {
            guard let flag = value as? Bool else { throw StoreError(code: 400, message: "完成状态无效") }
            if item.isCompleted != flag { item.isCompleted = flag }
        }
        if let value = fields["priority"] {
            guard let priority = value as? Int, (0...9).contains(priority) else {
                throw StoreError(code: 400, message: "优先级无效")
            }
            item.priority = priority
        }
        if let value = fields["url"] {
            if value is NSNull { item.url = nil }
            else if let text = value as? String, let url = URL(string: text), let scheme = url.scheme, !scheme.isEmpty {
                item.url = url
            } else { throw StoreError(code: 400, message: "网址无效") }
        }
        if let value = fields["due"] {
            if value is NSNull { item.dueDateComponents = nil }
            else if let parts = value as? [String: Any], let y = parts["year"] as? Int,
                let m = parts["month"] as? Int, let d = parts["day"] as? Int
            {
                var date = DateComponents(year: y, month: m, day: d,
                    hour: parts["hour"] as? Int, minute: parts["minute"] as? Int)
                if let zone = parts["timeZone"] as? String { date.timeZone = TimeZone(identifier: zone) }
                guard date.isValidDate(in: Calendar(identifier: .gregorian)) else {
                    throw StoreError(code: 400, message: "截止日期无效")
                }
                item.dueDateComponents = date
            } else { throw StoreError(code: 400, message: "截止日期无效") }
        }
    }
}

enum ConnectorStore {
    @MainActor static func run() async {
        let payload = FileHandle.standardInput.readDataToEndOfFile()
        let result: [String: Any]
        do {
            guard payload.count <= 13 * 1024 * 1024,
                let input = try JSONSerialization.jsonObject(with: payload) as? [String: Any],
                payload.count <= 1_048_576 || input["op"] as? String == "native-items"
            else { throw StoreError(code: 400, message: "请求格式无效") }
            let interactive = input["op"] as? String == "authorize"
            let app = NSApplication.shared
            app.setActivationPolicy(interactive ? .accessory : .prohibited)
            if interactive { app.activate() }
            let data = try await ReminderStore().handle(input)
            result = ["ok": true, "data": data]
        } catch let error as StoreError {
            result = ["ok": false, "status": error.code, "error": error.message]
        } catch {
            result = ["ok": false, "status": 503, "error": "Apple 提醒事项操作未能确认，请先重新读取"]
        }
        if let data = try? JSONSerialization.data(withJSONObject: result) {
            FileHandle.standardOutput.write(data + Data([10]))
        }
    }
}
