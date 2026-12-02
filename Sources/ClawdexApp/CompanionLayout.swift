import AppKit

/// Shared geometry for one session stack beside the sprite and a centered GitHub floor.
enum CompanionLayout {
    static let artInset: CGFloat = 8
    static let columnGap: CGFloat = 8
    static let rowGap: CGFloat = 7
    static let floorGap: CGFloat = 4
    static let floorHeight: CGFloat = 38

    static func dogWidth(_ pet: NSRect) -> CGFloat { max(48, pet.width - artInset * 2) }
    static func sideInset(_ pet: NSRect) -> CGFloat { dogWidth(pet) + columnGap - artInset }
    static func floorFrame(_ pet: NSRect) -> NSRect {
        let width = dogWidth(pet)
        return NSRect(x: pet.midX - (width * 3 + columnGap * 2) / 2,
                      y: pet.minY - floorGap - floorHeight,
                      width: width * 3 + columnGap * 2, height: floorHeight)
    }
    /// Default to the right; include outward badges when deciding whether to flip.
    static func sessionsOnLeft(_ pet: NSRect, screen: NSRect, extraWidth: CGFloat = 0) -> Bool {
        sessionFrame(index: 0, pet: pet).maxX + extraWidth >= screen.maxX - 4
    }

    /// Oldest session starts at the feet; each subsequent session stacks upward.
    /// Provider identity affects accent color only, never geometry.
    static func sessionFrame(index: Int, pet: NSRect, onLeft: Bool = false) -> NSRect {
        let width = dogWidth(pet)
        let x = onLeft ? pet.minX + artInset - columnGap - width
                       : pet.maxX - artInset + columnGap
        return NSRect(x: x, y: pet.minY + 10 + CGFloat(index) * (PillWindow.height + rowGap),
                      width: width, height: PillWindow.height)
    }

    /// Reserve each side independently, plus space above and below the pet.
    static func constrainedPet(_ pet: NSRect, screen: NSRect, left: CGFloat, right: CGFloat,
                               bottom: CGFloat, top: CGFloat = 0) -> NSRect {
        var result = pet
        let minX = screen.minX + 4 + left
        let maxX = screen.maxX - 4 - right - pet.width
        result.origin.x = maxX >= minX ? min(max(pet.minX, minX), maxX) : screen.midX - pet.width / 2
        result.origin.y = min(max(pet.minY, screen.minY + bottom + 4), screen.maxY - pet.height - top - 4)
        return result
    }
}
