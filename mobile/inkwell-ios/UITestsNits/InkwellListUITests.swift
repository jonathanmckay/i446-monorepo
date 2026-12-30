import XCTest

/// Task 6hq5JQ2RV5pPPHWc (2026-12-29): return in the Inkwell note editor
/// continues a bullet, a number and a checkbox, and an empty item breaks out.
/// Typed through the keyboard into the real new-notes editor, served by the fake.
final class InkwellListUITests: XCTestCase {
    private var app: XCUIApplication!

    override func setUp() {
        continueAfterFailure = false
        app = Nits.launch()
    }

    func testListContinuationAndBreakOut() {
        let editor = app.textViews.firstMatch
        XCTAssertTrue(editor.waitForExistence(timeout: 30), "new-notes editor on the root screen")
        editor.tap()
        func text() -> String { editor.value as? String ?? "<nil>" }

        // Bullet: one return continues it, a return on the empty item breaks out.
        editor.typeText("- milk\n")
        XCTAssertEqual(text(), "- milk\n- ", "bullet continued")
        editor.typeText("eggs\n")
        XCTAssertEqual(text(), "- milk\n- eggs\n- ")
        Nits.shot("inkwell-list-1-bullet")
        editor.typeText("\n")
        XCTAssertEqual(text(), "- milk\n- eggs\n", "empty bullet removed, list left")
        editor.typeText("plain\n")
        XCTAssertEqual(text(), "- milk\n- eggs\nplain\n", "a plain line gets a plain newline")

        // Numbers increment and keep the delimiter.
        editor.typeText("1. one\n")
        XCTAssertEqual(text(), "- milk\n- eggs\nplain\n1. one\n2. ", "number incremented")
        editor.typeText("two\n")
        XCTAssertTrue(text().hasSuffix("1. one\n2. two\n3. "))
        Nits.shot("inkwell-list-2-number")
        editor.typeText("\n")
        XCTAssertTrue(text().hasSuffix("1. one\n2. two\n"), "empty number removed")

        // Checkbox: a checked item continues as a fresh unchecked one.
        editor.typeText("- [x] paid\n")
        XCTAssertTrue(text().hasSuffix("- [x] paid\n- [ ] "), "checkbox continued unchecked")
        editor.typeText("file\n")
        XCTAssertTrue(text().hasSuffix("- [x] paid\n- [ ] file\n- [ ] "))
        Nits.shot("inkwell-list-3-checkbox")
        editor.typeText("\n")
        XCTAssertTrue(text().hasSuffix("- [x] paid\n- [ ] file\n"), "empty checkbox removed")

        // Indentation carries.
        editor.typeText("  - sub\n")
        XCTAssertTrue(text().hasSuffix("  - sub\n  - "), "indent kept")
        editor.typeText("\n")
        let final = "- milk\n- eggs\nplain\n1. one\n2. two\n- [x] paid\n- [ ] file\n  - sub\n"
        XCTAssertEqual(text(), final)
        Nits.shot("inkwell-list-4-final")

        // The buffer is what gets saved: the debounced put reaches the fake.
        XCTAssertTrue(Nits.wait(15) { (Nits.state()["note"] as? String) == final }, "the fake vault received the same text")
    }
}
