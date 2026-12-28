import Foundation

/// One rightward swipe on a ritual row completes it (JM 2026-12-28:
/// "completing tasks in watch should be one swipe not swipe and tap").
/// watchOS's own swipeActions only reveal a button, whatever allowsFullSwipe
/// says, so the row reads its own drag and these decide what it means.
/// Distances are points.
public enum SwipeComplete {
    /// Released this far right, the row completes.
    public static let commitDistance: Double = 56
    /// A flick: a shorter drag whose predicted end travels this far.
    public static let flickDistance: Double = 24
    public static let flickPredicted: Double = 120
    /// Rightward travel must be this many times the vertical travel, so
    /// scrolling the list never completes a row.
    public static let horizontalRatio: Double = 2

    static func horizontal(dx: Double, dy: Double) -> Bool {
        dx > 0 && dx >= abs(dy) * horizontalRatio
    }

    /// How far the row slides under the finger: 0 unless the drag is a
    /// rightward, mostly horizontal one.
    public static func offset(dx: Double, dy: Double) -> Double {
        horizontal(dx: dx, dy: dy) ? dx : 0
    }

    /// Whether the drag is past the point where letting go completes the row
    /// (the row shows its checkmark solid from here).
    public static func armed(dx: Double, dy: Double) -> Bool {
        horizontal(dx: dx, dy: dy) && dx >= commitDistance
    }

    /// Dragged this far, the row completes under the finger, without waiting
    /// for the release (and so even if the system cancels the drag).
    public static let fullDistance: Double = 96

    public static func full(dx: Double, dy: Double) -> Bool {
        horizontal(dx: dx, dy: dy) && dx >= fullDistance
    }

    /// Whether a drag that ended at (dx, dy) completes the row.
    public static func completes(dx: Double, dy: Double, predictedDx: Double) -> Bool {
        guard horizontal(dx: dx, dy: dy) else { return false }
        return dx >= commitDistance || (dx >= flickDistance && predictedDx >= flickPredicted)
    }
}
