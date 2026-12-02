import AppKit
import XCTest
@testable import clawdexd

final class CompanionLayoutTests: XCTestCase {
    func testStackGrowsUpwardOnEitherSideAtEveryScale() {
        for scale in [0.5, 0.75, 1.5] {
            let pet = NSRect(x: 400, y: 100, width: 192 * scale, height: 192 * scale)
            for left in [false, true] {
                let frames = (0..<5).map { CompanionLayout.sessionFrame(index: $0, pet: pet, onLeft: left) }
                XCTAssertEqual(Set(frames.map(\.minX)).count, 1)
                XCTAssertEqual(frames[0].minY, pet.minY + 10)
                for (lower, upper) in zip(frames, frames.dropFirst()) {
                    XCTAssertEqual(upper.minY - lower.maxY, CompanionLayout.rowGap)
                }
                if left { XCTAssertEqual(frames[0].maxX, pet.minX + CompanionLayout.artInset - CompanionLayout.columnGap) }
                else { XCTAssertEqual(frames[0].minX, pet.maxX - CompanionLayout.artInset + CompanionLayout.columnGap) }
            }
        }
    }

    func testSideFlipsAtRightEdgeIncludingBadgeAndRemainsStableAfterConstraint() {
        let screen = NSRect(x: -1440, y: 30, width: 1440, height: 870)
        for scale in [0.5, 0.75, 1.5] {
            var pet = NSRect(x: screen.minX + 10, y: 100, width: 192 * scale, height: 192 * scale)
            XCTAssertFalse(CompanionLayout.sessionsOnLeft(pet, screen: screen))
            pet.origin.x = screen.maxX - pet.width - CompanionLayout.sideInset(pet) - 8
            XCTAssertFalse(CompanionLayout.sessionsOnLeft(pet, screen: screen))
            XCTAssertTrue(CompanionLayout.sessionsOnLeft(pet, screen: screen, extraWidth: 20))
            pet.origin.x = screen.maxX - 10
            XCTAssertTrue(CompanionLayout.sessionsOnLeft(pet, screen: screen))
            let inset = CompanionLayout.sideInset(pet)
            pet = CompanionLayout.constrainedPet(pet, screen: screen, left: inset, right: inset, bottom: 42)
            XCTAssertTrue(CompanionLayout.sessionsOnLeft(pet, screen: screen))
            XCTAssertTrue(screen.contains(CompanionLayout.floorFrame(pet)))
            XCTAssertTrue(screen.contains(CompanionLayout.sessionFrame(index: 0, pet: pet, onLeft: true)))
        }
    }

    func testOnlyOccupiedSideReservesSpaceWithoutFloor() {
        let screen = NSRect(x: 0, y: 0, width: 1200, height: 900)
        let pet = NSRect(x: 0, y: 100, width: 144, height: 144)
        let inset = CompanionLayout.sideInset(pet)
        let rightStack = CompanionLayout.constrainedPet(pet, screen: screen, left: 0, right: inset, bottom: 0)
        XCTAssertEqual(rightStack.minX, 4)
        let leftStack = CompanionLayout.constrainedPet(pet, screen: screen, left: inset, right: 0, bottom: 0)
        XCTAssertEqual(leftStack.minX, inset + 4)
        XCTAssertTrue(screen.contains(CompanionLayout.sessionFrame(index: 0, pet: rightStack)))
        XCTAssertTrue(screen.contains(CompanionLayout.sessionFrame(index: 0, pet: leftStack, onLeft: true)))
    }

    func testPetReachesBothScreenEdgesWithPills() throws {
        guard let screen = NSScreen.main?.visibleFrame else { throw XCTSkip("needs a display") }
        let pet = PetWindow()
        let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
        speech.handle(event: "Stop", narration: nil, transcriptPath: nil,
            source: "app", root: "/tmp/app", agent: "claude")
        let pill = try XCTUnwrap(pet.childWindows?.compactMap { $0 as? PillWindow }.first)
        pet.dragStarted()
        for x in [screen.minX + 4, screen.maxX - pet.frame.width - 4] {
            pet.setFrameOrigin(NSPoint(x: x, y: screen.minY + 80))
            pet.dragMoved(stepDx: 20)
            XCTAssertEqual(pet.frame.minX, x)
            XCTAssertTrue(screen.contains(pill.frame))
        }
        pet.dragEnded()
    }

    func testMixedAndSingleProvidersFollowHorizontalAndVerticalDrags() throws {
        let visibleScreen = NSScreen.main?.visibleFrame
        let screen = visibleScreen ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        for agents in [["claude", "codex", "claude"], ["codex", "codex", "codex"], ["claude", "claude", "claude"]] {
            let pet = PetWindow()
            let speech = SpeechController(pet: pet, config: ClawdexConfig(messageVisibility: .none))
            for (index, agent) in agents.enumerated() {
                speech.handle(event: "Stop", narration: nil, transcriptPath: nil,
                    source: "app\(index)", root: "/tmp/app\(index)", agent: agent)
            }
            let pills = try XCTUnwrap(pet.childWindows).compactMap { $0 as? PillWindow }
            XCTAssertEqual(pills.count, 3)
            pet.dragStarted()
            for x in [screen.minX + 10, screen.maxX - pet.frame.width - 10, screen.minX + 10] {
                pet.setFrameOrigin(NSPoint(x: x, y: screen.minY + 80))
                pet.dragMoved(stepDx: 20)
                XCTAssertEqual(Set(pills.map { $0.frame.minX }).count, 1)
                XCTAssertEqual(pet.companionOnLeft, visibleScreen != nil && x > screen.midX)
                let frames = pills.sorted { $0.frame.minY < $1.frame.minY }.map(\.frame)
                for (index, frame) in frames.enumerated() {
                    XCTAssertEqual(frame, CompanionLayout.sessionFrame(index: index, pet: pet.frame, onLeft: pet.companionOnLeft))
                }
            }
            pet.setFrameOrigin(NSPoint(x: pet.frame.minX, y: screen.minY - 100))
            pet.dragMoved(stepDx: 0)
            if visibleScreen != nil { XCTAssertGreaterThanOrEqual(pet.frame.minY, screen.minY + 4) }
            let first = try XCTUnwrap(pills.min { $0.frame.minY < $1.frame.minY })
            XCTAssertEqual(first.frame.minY, pet.frame.minY + 10)
            pet.dragEnded()
            withExtendedLifetime(speech) {}
        }
    }
}
