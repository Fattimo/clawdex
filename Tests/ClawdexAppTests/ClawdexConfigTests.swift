import XCTest

@testable import clawdexd

final class ClawdexConfigTests: XCTestCase {
    func testOlderSettingsKeepTheirValuesWhenGitHubToggleIsMissing() throws {
        let old = Data(#"{"messageVisibility":"none","showSwitchboard":false,"petScale":1.1}"#.utf8)
        let config = try JSONDecoder().decode(ClawdexConfig.self, from: old)
        XCTAssertEqual(config.messageVisibility, .none)
        XCTAssertFalse(config.showSwitchboard)
        XCTAssertTrue(config.showGitHubSwitchboard)
        XCTAssertEqual(config.petScale, 1.1, accuracy: 0.001)
    }
    func testRetiredSettingsAreIgnoredOnDecodeAndNotSaved() throws {
        // Unknown legacy keys must not affect current settings, even with obsolete types.
        let old = Data(#"{"pinnedWorkspaces":["demo"],"showMouseTrail":true,"showSwitchboard":false}"#.utf8)
        let config = try JSONDecoder().decode(ClawdexConfig.self, from: old)
        XCTAssertFalse(config.showSwitchboard)
        let saved = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(config)) as? [String: Any])
        XCTAssertNil(saved["pinnedWorkspaces"])
        XCTAssertNil(saved["showMouseTrail"])
        XCTAssertNoThrow(try JSONDecoder().decode(ClawdexConfig.self, from: Data(#"{"pinnedWorkspaces":null,"showMouseTrail":"obsolete"}"#.utf8)))
    }

    func testConfigRoundTripsMessageVisibilitySwitchboardAndScale() throws {
        let path = FileManager.default.temporaryDirectory
            .appendingPathComponent("clawdex-config-\(UUID().uuidString).json")
        defer { try? FileManager.default.removeItem(at: path) }

        var config = ClawdexConfig()
        config.messageVisibility = .finalOnly
        config.showSwitchboard = false
        config.petScale = 1.1
        try config.save(to: path)

        let loaded = try ClawdexConfig.load(from: path)
        XCTAssertEqual(loaded.messageVisibility, .finalOnly)
        XCTAssertFalse(loaded.showSwitchboard)
        XCTAssertEqual(loaded.petScale, 1.1, accuracy: 0.001)
    }
}
