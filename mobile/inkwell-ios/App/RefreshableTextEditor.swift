import SwiftUI

/// A text editor you can pull down to refresh. SwiftUI's TextEditor has no
/// refreshable, and wrapping it in a ScrollView breaks caret auto-scroll
/// under the keyboard, so this is a UITextView (itself a UIScrollView) with
/// a UIRefreshControl. Falls back to TextEditor on macOS for the typecheck.
#if canImport(UIKit)
import UIKit
import InkwellCore

struct RefreshableTextEditor: UIViewRepresentable {
    @Binding var text: String
    /// nil = no pull-to-refresh (the capture sheet).
    var onRefresh: (() async -> Void)? = nil
    /// Image on the clipboard -> upload, return the text to insert at the
    /// caret (`![[…]]`), nil after a toast. nil = images can't be pasted.
    var onPasteImage: ((Data) async -> String?)? = nil
    var autofocus = false

    func makeUIView(context: Context) -> ImagePasteTextView {
        // TextKit 1 with contiguous layout (2026-11-07). The default TextKit 2
        // view lays out only the viewport and ESTIMATES the rest, badly with
        // the 1.18-1.65x heading fonts below: contentSize came up short, so a
        // long note bounced back before its last lines, and the estimate was
        // redone while typing, so caret auto-scroll and `replace`'s restored
        // offset landed on another line ("can't scroll all the way to the
        // bottom", "the window refocuses to a different line"). Contiguous
        // layout keeps contentSize exact; notes are small enough to afford it.
        // Built by hand (2026-12-05) so the view can be the paste-aware
        // subclass: the usingTextLayoutManager factory isn't guaranteed to
        // return a subclass instance. Same TextKit 1 stack it would build.
        let storage = NSTextStorage()
        let lm = NSLayoutManager()
        lm.allowsNonContiguousLayout = false
        storage.addLayoutManager(lm)
        let tc = NSTextContainer(size: CGSize(width: 0, height: CGFloat.greatestFiniteMagnitude))
        tc.widthTracksTextView = true
        lm.addTextContainer(tc)
        let tv = ImagePasteTextView(frame: .zero, textContainer: tc)
        tv.storage = storage   // nothing else holds the storage strongly
        tv.onPasteImage = onPasteImage
        tv.delegate = context.coordinator
        tv.backgroundColor = .clear
        tv.font = Self.mono()
        tv.adjustsFontForContentSizeCategory = true
        tv.textColor = UIColor(Theme.fg)
        tv.tintColor = UIColor(Theme.accent)
        tv.alwaysBounceVertical = true          // the pull works even on a short note
        tv.contentInsetAdjustmentBehavior = .never
        tv.keyboardDismissMode = .interactive
        tv.textContainerInset = UIEdgeInsets(top: 8, left: 4, bottom: 8, right: 4)
        if onRefresh != nil {
        let rc = UIRefreshControl()
        rc.tintColor = UIColor(Theme.accent)
        rc.attributedTitle = NSAttributedString(string: "refreshing new-notes",
            attributes: [.foregroundColor: UIColor(Theme.accent), .font: UIFont.monospacedSystemFont(ofSize: 11, weight: .regular)])
        rc.addTarget(context.coordinator, action: #selector(Coordinator.pulled(_:)), for: .valueChanged)
        tv.refreshControl = rc
        }
        // Coding keys = the shared KeyRow (2026-10-25: "janus and inkwell
        // extra keys should be the same, i like janus format better"), hosted
        // as the accessory so it rides the keyboard and interactive dismiss.
        // Replaces Inkwell's own UIKit row (round 3 #7, 2026-10-22); `[[` and
        // `- [ ]` survive as the markdown extras, inserted at the caret.
        tv.inputAccessoryView = KeyRowAccessory(markdown: true)
        tv.text = text
        Self.restyle(tv)
        if autofocus { DispatchQueue.main.async { tv.becomeFirstResponder() } }
        return tv
    }

    /// Live heading/table styling, Obsidian Live Preview style (2026-10-22):
    /// `#` lines grow h1 > h2 > h3 > h4 > body with the hashes dimmed, and a
    /// table's pipes and separator row dim so the cells read. The text itself
    /// is never touched; only attributes, so undo, saving and the sha merge
    /// see the same plain markdown. Skipped mid-IME composition (pinyin):
    /// rewriting attributes under marked text cancels it. `lines` limits the
    /// pass to the paragraphs touching that range: while typing only the
    /// edited lines are restyled, because re-laying out the whole note on
    /// every keystroke jumped the view to another line (2026-10-29).
    static func restyle(_ tv: UITextView, lines: NSRange? = nil) {
        guard tv.markedTextRange == nil else { return }
        let dim = UIColor(Theme.dim)
        let ts = tv.textStorage, ns = ts.string as NSString
        let selection = tv.selectedRange
        var span = NSRange(location: 0, length: ns.length)
        if let lines {
            // One character back as well: a return typed at the end of a
            // heading arrives in the heading font (typing attributes follow
            // the caret's paragraph since 2026-11-12) and belongs to the
            // paragraph above the caret; it must drop back to body like every
            // other line terminator, or TextKit 1 may size an empty trailing
            // line from it.
            let loc = min(max(lines.location - 1, 0), ns.length)
            let end = min(NSMaxRange(lines), ns.length)
            span = ns.paragraphRange(for: NSRange(location: loc, length: max(end - loc, 0)))
        }
        ts.beginEditing()
        ts.setAttributes(base, range: span)
        ns.enumerateSubstrings(in: span, options: .byLines) { line, r, _, _ in
            guard let line else { return }
            if let level = MarkdownLine.headingLevel(line) {
                // h1 28 · h2 22 · h3 20 · h4+ bold body, matching MarkdownView
                ts.addAttribute(.font, value: headingFont(level), range: r)
                let hashes = ns.range(of: String(repeating: "#", count: level), range: r)
                if hashes.location != NSNotFound { ts.addAttribute(.foregroundColor, value: dim, range: hashes) }
            } else if MarkdownLine.isTableSeparator(line) {
                ts.addAttribute(.foregroundColor, value: dim, range: r)
            } else if MarkdownLine.isTableRow(line) {
                var i = r.location
                while i < NSMaxRange(r) {
                    if ns.character(at: i) == 0x7C { ts.addAttribute(.foregroundColor, value: dim, range: NSRange(location: i, length: 1)) }
                    i += 1
                }
            }
        }
        ts.endEditing()
        if tv.selectedRange != selection { tv.selectedRange = selection }
        syncTypingAttributes(tv)   // the next keystroke still restyles its own line
    }

    /// Body-scaled monospace at `scale` x the body size; `headingFont` is the
    /// h1 28 / h2 22 / h3 20 / h4+ bold-body ladder shared with MarkdownView.
    static func mono(_ scale: CGFloat = 1, _ weight: UIFont.Weight = .regular) -> UIFont {
        let size = UIFont.preferredFont(forTextStyle: .body).pointSize
        return UIFontMetrics(forTextStyle: .body).scaledFont(for: .monospacedSystemFont(ofSize: (size * scale).rounded(), weight: weight))
    }
    static func headingFont(_ level: Int) -> UIFont { mono([1.65, 1.3, 1.18][safe: level - 1] ?? 1, .bold) }
    static var base: [NSAttributedString.Key: Any] { [.font: mono(), .foregroundColor: UIColor(Theme.fg)] }

    /// Typing attributes follow the paragraph the caret is in: heading font
    /// on a `#` line, body elsewhere (2026-11-12: JM 2026-11-09 "cursor shows
    /// on wrong line of inkwell when on the bottom right"). UIKit sizes the
    /// insertion caret from `typingAttributes`, and restyle used to pin them
    /// to the body font after every keystroke, so on an h1 line the caret
    /// shrank to body height and sat on the baseline of a 1.65x-tall line,
    /// a line too low to the eye, until the next tap let UIKit re-derive
    /// them. Called after every restyle and on every selection change, so
    /// the caret always has the height of the line it is on. The next
    /// keystroke's restyle still re-fonts the whole edited paragraph, so the
    /// font the typed character arrives in does not matter. Skipped mid-IME:
    /// UIKit owns the attributes under marked text.
    static func syncTypingAttributes(_ tv: UITextView) {
        guard tv.markedTextRange == nil else { return }
        let ns = tv.textStorage.string as NSString
        let loc = min(tv.selectedRange.location, ns.length)
        var start = 0, contentsEnd = 0   // the line without its terminator, as restyle sees it
        ns.getLineStart(&start, end: nil, contentsEnd: &contentsEnd, for: NSRange(location: loc, length: 0))
        var attrs = base
        if let level = MarkdownLine.headingLevel(ns.substring(with: NSRange(location: start, length: contentsEnd - start))) {
            attrs[.font] = headingFont(level)
        }
        tv.typingAttributes = attrs
    }

    func updateUIView(_ tv: ImagePasteTextView, context: Context) {
        context.coordinator.parent = self
        tv.onPasteImage = onPasteImage
        if tv.text != text { Self.replace(tv, with: text) }
    }

    /// Adopt text that changed outside the editor (a sync or a merged put)
    /// without moving the reader: assigning `tv.text` puts the caret at the
    /// end and scrolls there. The caret keeps its place, shifted by the
    /// length change when the edit landed above it, and the scroll offset
    /// stays put (2026-10-29: "the window refocuses to a different line").
    static func replace(_ tv: UITextView, with text: String) {
        let old = tv.text as NSString, new = text as NSString
        let sel = tv.selectedRange, offset = tv.contentOffset
        var prefix = 0
        let n = min(old.length, new.length)
        while prefix < n && old.character(at: prefix) == new.character(at: prefix) { prefix += 1 }
        let caret = sel.location <= prefix ? sel.location : sel.location + new.length - old.length
        tv.text = text
        restyle(tv)
        tv.selectedRange = NSRange(location: max(0, min(caret, new.length)), length: 0)
        tv.layoutIfNeeded()
        let maxY = max(0, tv.contentSize.height - tv.bounds.height + tv.adjustedContentInset.bottom)
        tv.setContentOffset(CGPoint(x: offset.x, y: min(max(offset.y, -tv.adjustedContentInset.top), maxY)), animated: false)
    }

    func makeCoordinator() -> Coordinator { Coordinator(self) }

    final class Coordinator: NSObject, UITextViewDelegate {
        var parent: RefreshableTextEditor
        init(_ parent: RefreshableTextEditor) { self.parent = parent }
        /// Union of the ranges edited since the last restyle (several while an
        /// IME composes), in post-edit coordinates.
        private var edited: NSRange? = nil
        func textViewDidChange(_ tv: UITextView) {
            if tv.markedTextRange == nil {
                RefreshableTextEditor.restyle(tv, lines: edited ?? tv.selectedRange)
                edited = nil
            }
            parent.text = tv.text
        }
        /// UIKit clears `typingAttributes` on every selection change; put the
        /// caret's paragraph font back so a tap onto a heading line gets a
        /// heading-height caret (see `syncTypingAttributes`).
        func textViewDidChangeSelection(_ tv: UITextView) {
            RefreshableTextEditor.syncTypingAttributes(tv)
        }

        /// Obsidian-style list autofill: on return, continue the current list
        /// item's marker (or break out of an empty one). Falls through to a
        /// plain newline for non-list lines.
        func textView(_ tv: UITextView, shouldChangeTextIn range: NSRange, replacementText text: String) -> Bool {
            let r = NSRange(location: range.location, length: (text as NSString).length)
            edited = edited.map { NSUnionRange($0, r) } ?? r
            guard text == "\n",
                  let edit = MarkdownList.onNewline(text: tv.text as NSString, selection: range),
                  let start = tv.position(from: tv.beginningOfDocument, offset: edit.range.location),
                  let end = tv.position(from: start, offset: edit.range.length),
                  let target = tv.textRange(from: start, to: end)
            else { return true }
            tv.replace(target, withText: edit.replacement)   // keeps undo intact
            if let caret = tv.position(from: tv.beginningOfDocument, offset: edit.cursor) {
                tv.selectedTextRange = tv.textRange(from: caret, to: caret)
            }
            RefreshableTextEditor.restyle(tv, lines: NSRange(location: edit.range.location,
                                                             length: (edit.replacement as NSString).length))
            edited = nil
            parent.text = tv.text   // `replace` doesn't fire textViewDidChange
            return false
        }
        @objc func pulled(_ rc: UIRefreshControl) {
            Task { @MainActor in
                let started = Date()
                await parent.onRefresh?()
                let remaining = 0.7 - Date().timeIntervalSince(started)
                if remaining > 0 { try? await Task.sleep(for: .seconds(remaining)) }
                rc.endRefreshing()
            }
        }
    }
}
/// Long-press → Paste a screenshot (2026-12-05: "I want to be able to paste a
/// picture from screenshot, that will be my primary use case"). A plain-text
/// UITextView hides Paste when the clipboard holds only an image; this one
/// offers it, hands the bytes to `onPasteImage` (upload to z_asts/) and
/// inserts the returned embed at the caret as it stands when the upload
/// lands. Image + text on the clipboard (e.g. an image copied from Safari,
/// which carries its URL) pastes as text. No paste prompt: hasImages only
/// detects, and the read happens inside a user-initiated paste.
final class ImagePasteTextView: UITextView {
    var onPasteImage: ((Data) async -> String?)? = nil
    var storage: NSTextStorage? = nil

    private var pastesImage: Bool {
        let pb = UIPasteboard.general
        return onPasteImage != nil && pb.hasImages && !pb.hasStrings
    }

    override func canPerformAction(_ action: Selector, withSender sender: Any?) -> Bool {
        if action == #selector(paste(_:)) && pastesImage { return isEditable }
        return super.canPerformAction(action, withSender: sender)
    }

    override func paste(_ sender: Any?) {
        guard pastesImage, let handler = onPasteImage else { return super.paste(sender) }
        let pb = UIPasteboard.general
        // Original bytes when the clipboard has them (no main-thread PNG
        // re-encode); VaultTabStore.jpeg downsizes either way.
        let raw = ["public.png", "public.jpeg", "public.heic"].lazy.compactMap { pb.data(forPasteboardType: $0) }.first
            ?? pb.image?.pngData()
        guard let raw else { return super.paste(sender) }
        Task { @MainActor in
            guard let s = await handler(raw) else { return }
            insertText(s)   // shouldChangeTextIn + textViewDidChange + undo
        }
    }
}

private extension Array {
    subscript(safe i: Int) -> Element? { indices.contains(i) ? self[i] : nil }
}
#else
struct RefreshableTextEditor: View {
    @Binding var text: String
    var onRefresh: (() async -> Void)? = nil
    var onPasteImage: ((Data) async -> String?)? = nil
    var autofocus = false
    var body: some View { TextEditor(text: $text) }
}
#endif
