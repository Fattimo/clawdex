import Foundation
import XCTest
@testable import clawdexd

final class HookTrailTests: XCTestCase {
    private func location() throws -> URL {
        let folder = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        addTeardownBlock { try? FileManager.default.removeItem(at: folder) }
        return folder.appendingPathComponent("hook-trail.log")
    }

    func testDisabledDoesNotTouchDisk() throws {
        let url = try location()
        HookTrail(url: url).record("event", enabled: false)
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
    }

    func testRotationKeepsOnlyOneBoundedBackupAndWholeUTF8Records() throws {
        let url = try location()
        let trail = HookTrail(url: url, maxBytes: 20)
        for _ in 0..<10 { trail.record("🐾 event", enabled: true) }
        let files = try FileManager.default.contentsOfDirectory(at: url.deletingLastPathComponent(), includingPropertiesForKeys: nil)
        XCTAssertEqual(Set(files.map(\.lastPathComponent)), ["hook-trail.log", "hook-trail.log.1"])
        for file in files {
            let data = try Data(contentsOf: file)
            XCTAssertLessThanOrEqual(data.count, 20)
            XCTAssertEqual(String(data: data, encoding: .utf8), "🐾 event\n")
        }
    }

    func testExistingFileAndOversizedRecordsStayBounded() throws {
        let url = try location()
        try Data(repeating: 120, count: 40).write(to: url)
        let trail = HookTrail(url: url, maxBytes: 20)
        trail.record(String(repeating: "x", count: 30), enabled: true)
        trail.record("event", enabled: true)
        XCTAssertEqual(try String(contentsOf: url, encoding: .utf8), "event\n")
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.appendingPathExtension("1").path))
    }

    func testConcurrentClientsKeepFilesBounded() throws {
        let url = try location()
        let trail = HookTrail(url: url, maxBytes: 128)
        DispatchQueue.concurrentPerform(iterations: 100) { trail.record("event-\($0)", enabled: true) }
        for file in [url, url.appendingPathExtension("1")] {
            let data = try Data(contentsOf: file)
            XCTAssertLessThanOrEqual(data.count, 128)
            XCTAssertTrue(String(decoding: data, as: UTF8.self).hasSuffix("\n"))
        }
    }
}
