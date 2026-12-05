// [INPUT] Connector bundle with the Python service and explicit user setup actions.
// [OUTPUT] Authorization and installation for the independent connector, with optional live section access.
// [POS] GUI entry and EventKit worker entry share one signed application identity.
// [PROTOCOL] Keep connector/AGENTS.md in sync.
import AppKit

@MainActor
private final class SetupWindow: NSObject, NSApplicationDelegate {
    private let window = NSPanel(
        contentRect: NSRect(x: 0, y: 0, width: 360, height: 142),
        styleMask: [.titled, .closable], backing: .buffered, defer: false)
    private let status = NSTextField(wrappingLabelWithString: "连接 Apple 提醒事项，让 Volair 和 Palboo 共用一份清单。")
    private var button: NSButton!

    func applicationDidFinishLaunching(_ notification: Notification) {
        window.title = "提醒事项连接器"
        window.isReleasedWhenClosed = false
        button = NSButton(title: "连接", target: self, action: #selector(connect))
        let content = NSStackView(views: [status, button])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 16
        content.edgeInsets = NSEdgeInsets(top: 16, left: 22, bottom: 16, right: 22)
        window.contentView = content
        window.center()
        window.makeKeyAndOrderFront(nil)
        NSApp.activate()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    @objc private func connect() {
        button.isEnabled = false
        status.stringValue = "正在检查本机提醒事项权限…"
        Task {
            do {
                try await ConnectorStore.authorize()
                let bundle = Bundle.main.bundleURL
                let sectionsAuthorized = try await Task.detached { try Self.install(bundle) }.value
                status.stringValue =
                    sectionsAuthorized
                    ? "已连接 Apple 提醒事项。"
                    : "已连接 Apple 提醒事项。分区归属暂不实时更新。"
                button.title = "重新检查"
            } catch {
                status.stringValue = error.localizedDescription
                button.title = "重试"
            }
            button.isEnabled = true
        }
    }

    private nonisolated static func install(_ bundle: URL) throws -> Bool {
        let engine = bundle.appendingPathComponent("Contents/Resources/engine")
        let process = Process()
        process.executableURL = engine.appendingPathComponent("runtime/bin/python3")
        process.currentDirectoryURL = engine
        process.arguments = ["-E", "-s", "-B", "-m", "connector.installer", bundle.path, "--configure-sections"]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = output
        try process.run()
        let bytes = output.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            throw NSError(
                domain: "app.volair.connector", code: Int(process.terminationStatus),
                userInfo: [NSLocalizedDescriptionKey: String(decoding: bytes, as: UTF8.self)])
        }
        let result = try? JSONDecoder().decode(SetupResult.self, from: bytes)
        return result?.sectionsAuthorized == true
    }

    private struct SetupResult: Decodable {
        let sectionsAuthorized: Bool
    }
}

@main
struct RemindersConnector {
    @MainActor static func main() async {
        if CommandLine.arguments.dropFirst().contains("--store") {
            await ConnectorStore.run()
            return
        }
        let app = NSApplication.shared
        let delegate = SetupWindow()
        app.setActivationPolicy(.accessory)
        app.delegate = delegate
        withExtendedLifetime(delegate) { app.run() }
    }
}
