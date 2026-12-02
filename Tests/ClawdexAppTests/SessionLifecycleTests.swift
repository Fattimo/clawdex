import AppKit
import XCTest
@testable import clawdexd

final class SessionLifecycleTests: XCTestCase {
    private func settle() { RunLoop.main.run(until: Date().addingTimeInterval(0.28)) }
    private func activePills(_ pet: PetWindow) -> [PillWindow] {
        (pet.childWindows ?? []).compactMap { $0 as? PillWindow }.filter { $0.isVisible && $0.alphaValue > 0.01 }
    }

    func testSameRepositoryHerdrOrchestratorsStaySeparateFromEachOtherAndOtherTerminals() {
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        let first = SpeechController.HerdrTarget(terminal: "t12", scope: "launch-12", socket: "/tmp/core.sock")
        let second = SpeechController.HerdrTarget(terminal: "t19", scope: "launch-19", socket: "/tmp/core.sock")
        for target in [first, second] {
            speech.handle(event: "Stop", narration: nil, transcriptPath: nil, source: "demo", root: "/tmp/demo",
                          agent: "claude", sessionID: target.scope, herdr: target)
        }
        speech.handle(event: "Stop", narration: nil, transcriptPath: nil, source: "demo", root: "/tmp/demo", agent: "claude")
        settle()
        XCTAssertEqual(activePills(pet).count, 3)
        XCTAssertTrue(activePills(pet).contains { $0.title.contains("t12") })
        XCTAssertTrue(activePills(pet).contains { $0.title.contains("t19") })
        speech.handle(event: "SessionEnd", narration: nil, transcriptPath: nil, source: "demo", root: "/tmp/demo",
                      agent: "claude", sessionID: first.scope, herdr: first)
        settle()
        XCTAssertEqual(activePills(pet).count, 2)
        XCTAssertFalse(activePills(pet).contains { $0.title.contains("t12") })
    }

    func testLitHerdrSessionsClearOnDefinitiveLivenessFailureAndScopeReuse() {
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        let old = SpeechController.HerdrTarget(terminal: "t12", scope: "old", socket: "/tmp/core.sock")
        var replacement = old
        replacement.scope = "new"
        func stop(_ target: SpeechController.HerdrTarget) {
            speech.handle(event: "Stop", narration: nil, transcriptPath: nil, source: "demo", root: "/tmp/demo",
                          agent: "claude", sessionID: target.scope, herdr: target)
        }
        stop(old); settle()
        speech.reconcileHerdrPresence([:]) // unavailable core: preserve known live state.
        settle()
        XCTAssertEqual(activePills(pet).count, 1)
        stop(replacement); settle()
        XCTAssertEqual(activePills(pet).count, 1)
        speech.reconcileHerdrPresence([old: false]) // late old-scope query cannot remove replacement.
        settle()
        XCTAssertEqual(activePills(pet).count, 1)
        speech.reconcileHerdrPresence([replacement: false])
        settle()
        XCTAssertTrue(activePills(pet).isEmpty)
    }

    func testHerdrPresenceValidatesParentageProcessAndLaunchScope() {
        let target = SpeechController.HerdrTarget(terminal: "t12", scope: "launch", socket: "/tmp/core.sock", agent: "claude")
        let object: [String: Any] = ["address": "t12", "parent": NSNull(), "state": "live",
                                   "foreground": ["pid": 101, "argv": ["claude"]]]
        func present(_ changed: [String: Any] = [:], scope: String = "launch") -> Bool? {
            SpeechController.herdrPresence(in: object.merging(changed) { _, new in new }, target: target,
                environment: { _ in ["HC_TERMINAL_ID": "t12", "HC_SCOPE": scope] })
        }
        XCTAssertEqual(present(), true)
        XCTAssertEqual(present(["parent": "t19"]), false)
        XCTAssertEqual(present(["state": "finished"]), false)
        XCTAssertEqual(present(["foreground": ["pid": 101, "argv": ["zsh"]]]), false)
        XCTAssertEqual(present(["foreground": ["pid": 101, "argv": ["codex"]]]), false)
        XCTAssertEqual(present(scope: "new-launch"), false)
        XCTAssertNil(SpeechController.herdrPresence(in: object, target: target, environment: { _ in nil }))
        XCTAssertEqual(SpeechController.herdrPresence(in: ["error": ["kind": "not_found"]], target: target), false)
        XCTAssertNil(SpeechController.herdrPresence(in: ["error": ["kind": "unavailable"]], target: target))
    }

    func testHerdrLookupReadsStructuredErrorsFromStderr() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: directory) }
        let executable = directory.appendingPathComponent("hc")
        let target = SpeechController.HerdrTarget(terminal: "tzz", scope: "launch", socket: "/tmp/core.sock")
        for kind in ["not_found", "unavailable"] {
            try "#!/bin/sh\nprintf '%s\\n' '{\"error\":{\"kind\":\"\(kind)\"}}' >&2\nexit 3\n".write(to: executable, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: executable.path)
            let result = SpeechController.herdrIsAlive(target, executable: executable)
            if kind == "not_found" { XCTAssertEqual(result, false) }
            else { XCTAssertNil(result) }
        }
    }

    func testAgentAccentsStayInTheirWarmOrCoolFamilies() throws {
        for index in 0..<8 {
            let warm = try XCTUnwrap(SpeechController.sessionAccent(agent: "claude", index: index).usingColorSpace(.deviceRGB))
            let cool = try XCTUnwrap(SpeechController.sessionAccent(agent: "codex", index: index).usingColorSpace(.deviceRGB))
            XCTAssertGreaterThan(warm.redComponent, warm.blueComponent)
            XCTAssertGreaterThan(cool.blueComponent, cool.redComponent)
        }
    }

    func testStructuredTurnStateRejectsQuotedAbortAndOldCompletion() {
        var state = SpeechController.TranscriptScan()
        SpeechController.scan("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_started\",\"turn_id\":\"new\"}}\n", into: &state)
        let quoted = #"{"type":"response_item","payload":{"type":"function_call_output","output":"<turn_aborted> example </turn_aborted>"}}"#
        SpeechController.scan(quoted + "\n", into: &state)
        XCTAssertFalse(state.sawAbort); XCTAssertEqual(state.codexReady, false)
        SpeechController.scan("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_complete\",\"turn_id\":\"old\"}}\n", into: &state)
        XCTAssertEqual(state.codexReady, false)
        SpeechController.scan("{\"type\":\"event_msg\",\"payload\":{\"type\":\"task_complete\",\"turn_id\":\"new\"}}\n", into: &state)
        XCTAssertEqual(state.codexReady, true)
    }

    func testInternalCodexHooksCannotRelightOrReplaceBusyParent() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("clawdex-worker-\(UUID()).jsonl")
        defer { try? FileManager.default.removeItem(at: file) }
        try #"{"type":"session_meta","payload":{"source":{"subagent":{"other":"guardian"}}}}"#
            .appending("\n").write(to: file, atomically: true, encoding: .utf8)
        XCTAssertTrue(SpeechController.isCodexSubagentTranscript(path: file.path))
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        speech.handle(event: "UserPromptSubmit", narration: nil, transcriptPath: nil,
            source: "demo", root: "/tmp/demo", agent: "codex", sessionID: "parent", turnID: "parent-turn")
        settle(); let pill = try XCTUnwrap(activePills(pet).first)
        // Rollout-backed workers may inherit the parent hook's session ID;
        // ephemeral internal clients may have a separate ID and no rollout.
        for (transcript, session) in [(file.path, "parent"), ("", "internal")] {
            for event in ["SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"] {
                speech.handle(event: event, narration: nil, transcriptPath: transcript,
                    source: "demo", root: "/tmp/demo", agent: "codex", sessionID: session, turnID: "worker-turn")
                settle()
                XCTAssertEqual(activePills(pet).count, 1)
                XCTAssertEqual(pill.alphaValue, 0.55, accuracy: 0.02, "\(session) \(event)")
            }
        }
        speech.handle(event: "Stop", narration: nil, transcriptPath: nil,
            source: "demo", root: "/tmp/demo", agent: "codex", sessionID: "parent", turnID: "parent-turn")
        settle(); XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
    }

    func testCodexSubagentMetadataRequiresStructuredSessionSource() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("clawdex-meta-\(UUID()).jsonl")
        defer { try? FileManager.default.removeItem(at: file) }
        for line in [
            #"{"type":"session_meta","payload":{"source":"cli"}}"#,
            #"{"type":"response_item","payload":{"source":{"subagent":"quoted"}}}"#,
            #"{"type":"session_meta","payload":{"source": "subagent"}}"#,
            "invalid JSON"
        ] {
            try (line + "\n").write(to: file, atomically: true, encoding: .utf8)
            XCTAssertFalse(SpeechController.isCodexSubagentTranscript(path: file.path))
        }
        XCTAssertFalse(SpeechController.isCodexSubagentTranscript(path: ""))
    }

    func testClearKeepsNeutralDotUntilNewActivity() throws {
        for agent in ["claude", "codex"] {
            let pet = PetWindow()
            let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
            func send(_ event: String, source: String = "") {
                speech.handle(event: event, narration: nil, transcriptPath: nil,
                    source: "demo", root: "/tmp/demo", agent: agent,
                    sessionID: "session", sessionSource: source)
            }
            send("Stop"); settle()
            let pill = try XCTUnwrap(activePills(pet).first)
            let view = try XCTUnwrap(pill.contentView as? PillView)
            XCTAssertTrue(view.lit)
            send("SessionStart", source: "clear"); settle()
            XCTAssertTrue(view.neutral); XCTAssertFalse(view.lit)
            XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
            XCTAssertEqual(view.bodyAlpha, 0.85, accuracy: 0.02)
            send("Stop"); settle()
            XCTAssertTrue(view.neutral)
            send("UserPromptSubmit"); settle()
            XCTAssertFalse(view.neutral); XCTAssertFalse(view.lit)
            send("Stop"); settle()
            XCTAssertFalse(view.neutral); XCTAssertTrue(view.lit)
        }
    }

    func testCurrentStopLightsAndNextTurnDimsWithoutAUserPromptHook() throws {
        let file = FileManager.default.temporaryDirectory.appendingPathComponent("clawdex-turns-\(UUID()).jsonl")
        defer { try? FileManager.default.removeItem(at: file) }
        func event(_ name: String, _ turn: String) -> String {
            "{\"type\":\"event_msg\",\"payload\":{\"type\":\"\(name)\",\"turn_id\":\"\(turn)\"}}\n"
        }
        try event("task_started", "first").write(to: file, atomically: true, encoding: .utf8)
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        speech.handle(event: "Stop", narration: nil, transcriptPath: file.path,
            source: "demo", root: "/tmp/demo", agent: "codex", turnID: "first")
        settle(); let pill = try XCTUnwrap(activePills(pet).first)
        XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
        let handle = try FileHandle(forWritingTo: file); defer { try? handle.close() }
        try handle.seekToEnd(); try handle.write(contentsOf: Data(event("task_complete", "first").utf8))
        RunLoop.main.run(until: Date().addingTimeInterval(0.75))
        XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
        try handle.write(contentsOf: Data(event("task_started", "second").utf8))
        RunLoop.main.run(until: Date().addingTimeInterval(0.75))
        speech.handle(event: "Stop", narration: nil, transcriptPath: file.path,
            source: "demo", root: "/tmp/demo", agent: "codex", turnID: "first")
        settle(); XCTAssertEqual(pill.alphaValue, 0.55, accuracy: 0.02)
    }

    func testIdleCompactionRestoresReadinessButMidTurnCompactionStaysDim() throws {
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        func send(_ event: String, _ source: String = "") {
            speech.handle(event: event, narration: nil, transcriptPath: nil,
                source: "demo", root: "/tmp/demo", agent: "claude", sessionID: "s", sessionSource: source)
            settle()
        }
        send("UserPromptSubmit"); send("Stop")
        let pill = try XCTUnwrap(activePills(pet).first)
        XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
        // Idle auto-compaction: PreCompact, SubagentStop, SessionStart(compact), no Stop.
        send("PreCompact"); XCTAssertEqual(pill.alphaValue, 0.55, accuracy: 0.02)
        send("SubagentStop"); send("SessionStart", "compact")
        XCTAssertEqual(pill.alphaValue, 1, accuracy: 0.02)
        // Mid-turn compaction keeps the working turn dim.
        send("UserPromptSubmit"); send("PreCompact"); send("SessionStart", "compact")
        XCTAssertEqual(pill.alphaValue, 0.55, accuracy: 0.02)
    }
    func testHerdrClickActivatesAppBeforeCodexDeepLinkOrRootChecks() throws {
        let pet = PetWindow()
        var activated: [String] = []
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none),
            activateApplication: { activated.append($0) })
        let target = SpeechController.HerdrTarget(terminal: "t12", scope: "launch", socket: "/tmp/core.sock")
        for agent in ["claude", "codex"] {
            speech.handle(event: "Stop", narration: nil, transcriptPath: "/tmp/rollout-11111111-1111-4111-8111-111111111111.jsonl",
                source: "demo", root: "", agent: agent, app: "com.openai.codex", herdr: target)
        }
        settle()
        let pills = pet.childWindows?.compactMap { $0 as? PillWindow } ?? []
        XCTAssertEqual(pills.count, 2)
        for pill in pills { pill.onClick?() }
        XCTAssertEqual(activated, ["dev.herdr.app", "dev.herdr.app"])
    }

    func testHerdrBubbleRetainsActivationTargetWithoutSwitchboard() throws {
        let pet = PetWindow()
        var activated: [String] = []
        let speech = SpeechController(pet: pet, config: ClawdexConfig(showSwitchboard: false),
            activateApplication: { activated.append($0) })
        speech.handle(event: "Stop", narration: "Done", transcriptPath: nil, source: "demo", root: "",
            agent: "codex", herdr: .init(terminal: "t12", scope: "launch", socket: "/tmp/core.sock"))
        settle()
        try XCTUnwrap(pet.childWindows?.compactMap { $0 as? SpeechBubbleWindow }.first).onOpen?()
        XCTAssertEqual(activated, ["dev.herdr.app"])
    }

    func testSameBasenameProjectsHaveIndependentHookEntries() {
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        for root in ["/tmp/one/demo", "/tmp/two/demo"] {
            speech.handle(event: "Stop", narration: nil, transcriptPath: nil, source: "demo", root: root, agent: "codex")
        }
        settle()
        XCTAssertEqual(activePills(pet).count, 2)
    }

    func testWorktreeHookWithSameSessionKeepsOneEntryAndRejectsOldEnd() throws {
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        for root in ["/tmp/project", "/tmp/worktree/project"] {
            speech.handle(event: "UserPromptSubmit", narration: nil, transcriptPath: nil,
                source: "project", root: root, agent: "codex", sessionID: "current", turnID: "turn")
        }
        speech.handle(event: "SessionEnd", narration: nil, transcriptPath: nil,
            source: "project", root: "/tmp/worktree/project", agent: "codex", sessionID: "old")
        settle()
        XCTAssertEqual(activePills(pet).count, 1)
        XCTAssertEqual(try XCTUnwrap(activePills(pet).first).alphaValue, 0.55, accuracy: 0.02)
    }

    func testResumeRestoresSavedTurnAndRejectsBackgroundFork() throws {
        let temp = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: temp) }
        let main = "11111111-1111-4111-8111-111111111111"
        let fork = "22222222-2222-4222-8222-222222222222"
        func transcript(_ thread: String, parent: String? = nil, state: String = "task_complete") throws -> URL {
            let file = temp.appendingPathComponent("rollout-\(thread).jsonl")
            var payload: [String: Any] = ["id": thread, "source": "cli"]
            if let parent { payload["forked_from_id"] = parent }
            var data = try JSONSerialization.data(withJSONObject: ["type": "session_meta", "payload": payload])
            data.append(Data("\n".utf8))
            data.append(try JSONSerialization.data(withJSONObject: ["type": "event_msg", "payload": ["type": state, "turn_id": "turn"]]))
            data.append(Data("\n".utf8))
            try data.write(to: file)
            return file
        }
        let mainFile = try transcript(main)
        let forkFile = try transcript(fork, parent: main)
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        func send(_ event: String, thread: String = main, path: URL? = nil, source: String = "") {
            speech.handle(event: event, narration: nil, transcriptPath: (path ?? mainFile).path,
                source: "demo", root: "/tmp/demo", agent: "codex", sessionID: thread, sessionSource: source, turnID: "turn")
        }
        send("SessionStart", source: "resume"); settle()
        let view = try XCTUnwrap(pet.childWindows?.compactMap { $0 as? PillWindow }.first?.contentView as? PillView)
        XCTAssertTrue(view.lit)
        send("UserPromptSubmit"); settle(); XCTAssertFalse(view.lit)
        send("PreToolUse", thread: fork, path: forkFile)
        send("Stop"); settle(); XCTAssertTrue(view.lit)
        send("PreToolUse", thread: fork, path: forkFile); settle(); XCTAssertTrue(view.lit)
        send("SessionStart", source: "clear"); settle(); XCTAssertTrue(view.neutral)
        send("SessionStart", source: "resume"); settle()
        XCTAssertFalse(view.neutral); XCTAssertTrue(view.lit)
        _ = try transcript(main, state: "task_started")
        send("SessionStart", source: "resume"); settle(); XCTAssertFalse(view.lit)
        send("Stop"); settle(); XCTAssertTrue(view.lit)
        send("SessionEnd"); settle(); XCTAssertTrue(activePills(pet).isEmpty)
    }

}
