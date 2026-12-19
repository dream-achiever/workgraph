# SPDX-License-Identifier: Apache-2.0
# ruff: noqa: E501  (Swift source text, not Python)
"""Source of the native notifier app (Swift, ``UserNotifications``), no AppleScript.

The source is constant: everything that changes per Mac (queue file, click
target, the rating command) is read from the app's own ``Info.plist`` keys
``WorkgraphQueue``, ``WorkgraphTarget``, ``WorkgraphRate`` (argv list) and
``WorkgraphHome``. Built by ``notifier.ensure_app`` with ``swiftc`` (Xcode
Command Line Tools).

What the app does, same as the AppleScript app it replaces:

- started with a queue: post each ``title<TAB>body`` line, in order, then quit;
- started with an empty queue, reopened (Spotlight, Dock) or a banner clicked:
  open the files in the target file (one per line) in Preview;
- a banner posted with its own ``workgraph-study://`` link (third column of
  the queue line) runs that link like an opened link when clicked, instead of
  opening the target files (the site sign-in reminder opens sign-in pages);
- opened with a ``workgraph-study://`` link: run the rating command with the
  link and show its answer as a banner.
"""

from __future__ import annotations

SOURCE = r"""// workgraph study notifier (native; no AppleScript)
import Cocoa
import UserNotifications

func setting(_ key: String) -> String {
    return (Bundle.main.object(forInfoDictionaryKey: key) as? String) ?? ""
}

func readText(_ path: String) -> String {
    return (try? String(contentsOfFile: path, encoding: .utf8)) ?? ""
}

final class Notifier: NSObject, NSApplicationDelegate, UNUserNotificationCenterDelegate {
    var handled = false  // a link or a click decides what happens

    func applicationWillFinishLaunching(_ n: Notification) {
        UNUserNotificationCenter.current().delegate = self
    }

    func applicationDidFinishLaunching(_ n: Notification) {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { self.drain() }
    }

    func drain() {
        if handled { return }
        let queue = setting("WorkgraphQueue")
        let txt = readText(queue)
        try? FileManager.default.removeItem(atPath: queue)
        var items: [(String, String, String)] = []
        for line in txt.components(separatedBy: "\n") {
            let parts = line.components(separatedBy: "\t")
            if parts.count >= 2 {
                items.append((parts[0], parts[1], parts.count >= 3 ? parts[2] : ""))
            }
        }
        if items.isEmpty {
            openTarget()
            quit()
            return
        }
        post(items) { self.quit() }
    }

    func post(_ items: [(String, String, String)], then done: @escaping () -> Void) {
        let center = UNUserNotificationCenter.current()
        center.requestAuthorization(options: [.alert, .sound]) { ok, err in
            if !ok {
                let why = err?.localizedDescription ?? "notifications are off for this app"
                FileHandle.standardError.write(("not allowed: " + why + "\n").data(using: .utf8)!)
                DispatchQueue.main.async { exit(3) }
                return
            }
            let group = DispatchGroup()
            for (title, body, link) in items {
                let content = UNMutableNotificationContent()
                content.title = title
                content.body = body
                if link.hasPrefix("workgraph-study://") { content.userInfo = ["link": link] }
                let req = UNNotificationRequest(
                    identifier: UUID().uuidString, content: content, trigger: nil)
                group.enter()
                center.add(req) { _ in group.leave() }
                Thread.sleep(forTimeInterval: 0.4)  // the last one ends on top
            }
            group.notify(queue: .main) { done() }
        }
    }

    func openTarget() {
        let files = readText(setting("WorkgraphTarget"))
            .components(separatedBy: "\n").filter { !$0.isEmpty }
        if files.isEmpty { return }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        p.arguments = ["-a", "Preview"] + files
        try? p.run()
        p.waitUntilExit()
    }

    func rate(_ link: String) -> (String, String) {
        let argv = (Bundle.main.object(forInfoDictionaryKey: "WorkgraphRate") as? [String]) ?? []
        let signin = link.hasPrefix("workgraph-study://signin/")
        let ok = signin ? "Sign-in pages opened" : "Study rating saved"
        let bad = signin ? "Sign-in pages not opened" : "Study rating not saved"
        guard let exe = argv.first else { return (bad, "no command") }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: exe)
        p.arguments = Array(argv.dropFirst()) + [link]
        var env = ProcessInfo.processInfo.environment
        env["WORKGRAPH_HUB_HOME"] = setting("WorkgraphHome")
        p.environment = env
        let out = Pipe()
        p.standardOutput = out
        p.standardError = out
        do { try p.run() } catch { return (bad, "\(error)") }
        p.waitUntilExit()
        let text = String(data: out.fileHandleForReading.readDataToEndOfFile(), encoding: .utf8)?
            .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        return (p.terminationStatus == 0 ? ok : bad, text)
    }

    func application(_ app: NSApplication, open urls: [URL]) {
        handled = true
        let results = urls.map { (u: URL) -> (String, String, String) in
            let (t, b) = rate(u.absoluteString)
            return (t, b, "")
        }
        post(results) { self.quit() }
    }

    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        openTarget()
        return false
    }

    func userNotificationCenter(
        _ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse,
        withCompletionHandler done: @escaping () -> Void
    ) {
        handled = true
        let link = r.notification.request.content.userInfo["link"] as? String ?? ""
        done()
        if link.hasPrefix("workgraph-study://") {
            let (t, b) = rate(link)
            post([(t, b, "")]) { self.quit() }
            return
        }
        openTarget()
        quit()
    }

    func userNotificationCenter(
        _ c: UNUserNotificationCenter, willPresent n: UNNotification,
        withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        done([.banner, .list])
    }

    func quit() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { NSApp.terminate(nil) }
    }
}

let app = NSApplication.shared
let delegate = Notifier()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
"""
