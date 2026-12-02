import Foundation
import Darwin

/// Local process and repository identities shared by session lifecycle checks.
enum SessionIdentity {
    /// Exec-time metadata, used only locally to verify a terminal launch scope.
    static func environment(pid: Int) -> [String: String]? {
        guard pid > 0, pid <= Int(Int32.max) else { return nil }
        var mib: [Int32] = [CTL_KERN, KERN_PROCARGS2, Int32(pid)]
        var size = 0
        guard sysctl(&mib, 3, nil, &size, nil, 0) == 0, size > MemoryLayout<Int32>.size, size <= 1 << 20 else { return nil }
        var buffer = [UInt8](repeating: 0, count: size)
        guard sysctl(&mib, 3, &buffer, &size, nil, 0) == 0, size > MemoryLayout<Int32>.size, size <= buffer.count else { return nil }
        return environment(procargs: Array(buffer[..<size]))
    }

    /// Parse argc, executable, argv, then environment from KERN_PROCARGS2.
    static func environment(procargs: [UInt8]) -> [String: String]? {
        let header = MemoryLayout<Int32>.size
        guard procargs.count > header else { return nil }
        let argc = procargs[0..<header].withUnsafeBytes { $0.loadUnaligned(as: Int32.self) }
        guard argc >= 0, argc < 4096 else { return nil }
        var index = header
        func skipString() { while index < procargs.count, procargs[index] != 0 { index += 1 } }
        func skipNULs() { while index < procargs.count, procargs[index] == 0 { index += 1 } }
        skipString(); skipNULs()                         // exec path + padding
        for _ in 0..<argc {
            guard index < procargs.count else { return nil }
            skipString(); index += 1
        }
        var result: [String: String] = [:]
        while index < procargs.count, procargs[index] != 0 {
            let start = index
            skipString()
            let entry = procargs[start..<index]
            index += 1
            guard let text = String(bytes: entry, encoding: .utf8), let separator = text.firstIndex(of: "=") else { continue }
            result[String(text[..<separator])] = String(text[text.index(after: separator)...])
        }
        return result
    }

    static func repositoryIdentity(_ root: String) -> String? {
        func smallText(_ url: URL) -> String? {
            guard let file = try? FileHandle(forReadingFrom: url) else { return nil }
            defer { try? file.close() }
            guard let data = try? file.read(upToCount: 4097), data.count <= 4096 else { return nil }
            return String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        let entry = URL(fileURLWithPath: canonical(root)).appendingPathComponent(".git")
        var directory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: entry.path, isDirectory: &directory) else { return nil }
        var git = entry
        if !directory.boolValue {
            guard let value = smallText(entry), value.hasPrefix("gitdir: ") else { return nil }
            git = URL(fileURLWithPath: String(value.dropFirst(8)), relativeTo: entry.deletingLastPathComponent()).standardizedFileURL
        }
        if let common = smallText(git.appendingPathComponent("commondir")), !common.isEmpty {
            git = URL(fileURLWithPath: common, relativeTo: URL(fileURLWithPath: git.path, isDirectory: true)).standardizedFileURL
        }
        return canonical(git.path)
    }

    private static func canonical(_ path: String) -> String {
        URL(fileURLWithPath: path).standardizedFileURL.resolvingSymlinksInPath().path
    }
}
