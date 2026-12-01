import Foundation

/// Opt-in socket diagnostics, bounded to two files of at most 5 MiB each.
/// Keep the handle and byte count in the daemon: hooks need no logging process
/// or per-event file-size query. Socket clients can arrive concurrently.
final class HookTrail {
    private let url: URL
    private let maxBytes: Int
    private let lock = NSLock()
    private var handle: FileHandle?
    private var bytes = 0

    init(url: URL = URL(fileURLWithPath: NSHomeDirectory() + "/.clawdex/hook-trail.log"),
         maxBytes: Int = 5 * 1024 * 1024) {
        self.url = url
        self.maxBytes = maxBytes
    }

    deinit { try? handle?.close() }

    func record(_ line: String, enabled: Bool) {
        guard enabled else { return }
        let data = Data((line + "\n").utf8)
        guard data.count <= maxBytes else { return }
        lock.lock()
        defer { lock.unlock() }
        do {
            if handle == nil { try open() }
            if bytes + data.count > maxBytes {
                try handle?.close()
                handle = nil
                let backup = url.appendingPathExtension("1")
                if FileManager.default.fileExists(atPath: backup.path) {
                    try FileManager.default.removeItem(at: backup)
                }
                try FileManager.default.moveItem(at: url, to: backup)
                try open()
            }
            try handle?.write(contentsOf: data)
            bytes += data.count
        } catch {
            try? handle?.close()
            handle = nil
        }
    }

    private func open() throws {
        let files = FileManager.default
        try files.createDirectory(at: url.deletingLastPathComponent(), withIntermediateDirectories: true)
        if !files.fileExists(atPath: url.path) {
            guard files.createFile(atPath: url.path, contents: nil, attributes: [.posixPermissions: 0o600]) else {
                throw CocoaError(.fileWriteUnknown)
            }
        }
        let file = try FileHandle(forWritingTo: url)
        do {
            let size = try file.seekToEnd()
            // An oversized legacy trail must not become an oversized backup.
            if size > UInt64(maxBytes) {
                try file.truncate(atOffset: 0)
                try file.seek(toOffset: 0)
                bytes = 0
            } else {
                bytes = Int(size)
            }
            handle = file
        } catch {
            try? file.close()
            throw error
        }
    }
}
