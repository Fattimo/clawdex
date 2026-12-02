import XCTest
@testable import clawdexd

final class SessionIdentityTests: XCTestCase {
    func testProcessEnvironmentSkipsArgumentsAndParsesLaunchScope() {
        var argc: Int32 = 2
        var bytes = withUnsafeBytes(of: &argc) { Array($0) }
        bytes += Array("/usr/bin/agent\0\0agent\0HC_SCOPE=argument\0HC_SCOPE=launch\0HC_TERMINAL_ID=t12\0VALUE=a=b\0\0".utf8)
        let environment = SessionIdentity.environment(procargs: bytes)
        XCTAssertEqual(environment?["HC_SCOPE"], "launch")
        XCTAssertEqual(environment?["HC_TERMINAL_ID"], "t12")
        XCTAssertEqual(environment?["VALUE"], "a=b")
        XCTAssertNil(SessionIdentity.environment(procargs: [1, 0]))
        XCTAssertNil(SessionIdentity.environment(pid: 0))
    }

    func testRepositoryIdentityFollowsWorktreeCommonDirectory() throws {
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: temp) }
        let original = temp.appendingPathComponent("projects/app")
        let worktree = temp.appendingPathComponent("worktrees/app")
        let git = original.appendingPathComponent(".git")
        let workGit = git.appendingPathComponent("worktrees/branch")
        try FileManager.default.createDirectory(at: workGit, withIntermediateDirectories: true)
        try FileManager.default.createDirectory(at: worktree, withIntermediateDirectories: true)
        try "gitdir: \(workGit.path)\n".write(to: worktree.appendingPathComponent(".git"), atomically: true, encoding: .utf8)
        try "../..\n".write(to: workGit.appendingPathComponent("commondir"), atomically: true, encoding: .utf8)
        XCTAssertEqual(SessionIdentity.repositoryIdentity(original.path), SessionIdentity.repositoryIdentity(worktree.path))
        XCTAssertEqual(SessionIdentity.repositoryIdentity(original.path), git.path)
    }
}
