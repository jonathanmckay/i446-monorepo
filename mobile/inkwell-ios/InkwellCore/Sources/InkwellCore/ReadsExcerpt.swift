import Foundation

/// The jm reads feed shows the start of a long item; the whole item opens on
/// a tap (2026-12-17, JM: "each card should be limited in length - i.e. 100
/// words or so, and I'd have to click in for more").
public enum ReadsExcerpt {
    public static let words = 100
    /// Chinese and Japanese have no spaces between words: a character counts
    /// as this much of a word, so 100 words is about 165 characters.
    static let cjkWeight = 0.6
    /// An item this little over the limit is shown whole: a tap for the last
    /// dozen words is worse than a slightly longer card.
    static let slack = 1.2

    static func isCJK(_ ch: Character) -> Bool {
        guard let v = ch.unicodeScalars.first?.value else { return false }
        return (0x3040...0x30FF).contains(v) || (0x3400...0x4DBF).contains(v)
            || (0x4E00...0x9FFF).contains(v) || (0xF900...0xFAFF).contains(v)
    }

    /// Length in words. A word is a run of non-space, non-CJK characters with
    /// a letter or digit in it ("$1.2", "don't" are one each; a lone dash is none).
    public static func count(_ text: String) -> Double {
        var n = 0.0, inRun = false, counted = false
        for ch in text {
            if ch.isWhitespace { inRun = false; continue }
            if isCJK(ch) { n += cjkWeight; inRun = false; continue }
            if !inRun { inRun = true; counted = false }
            if !counted && (ch.isLetter || ch.isNumber) { n += 1; counted = true }
        }
        return n
    }

    /// The first `limit` words of `text`, and whether anything was left out.
    /// Ends at a sentence when one closes in the last quarter, else at a word
    /// with "…". Line breaks before the cut are kept.
    public static func cut(_ text: String, words limit: Int = words) -> (text: String, cut: Bool) {
        let cap = Double(limit)
        guard count(text) > cap * slack else { return (text, false) }
        var n = 0.0, inRun = false, counted = false
        var runStart = text.startIndex, stop = text.endIndex
        var sentence: String.Index?           // just past the last usable sentence end
        var lastSolid: Character?             // last non-space character, closing quotes skipped
        var i = text.startIndex
        scan: while i < text.endIndex {
            let ch = text[i]
            if ch.isWhitespace {
                // "." only ends a sentence before a space: "$1.2 billion" does not.
                if let l = lastSolid, ".!?؟".contains(l), n >= cap * 0.75 { sentence = i }
                inRun = false
            } else if isCJK(ch) {
                if n + cjkWeight > cap + 1e-9 { stop = i; break scan }   // 0.6 sums drift
                n += cjkWeight; inRun = false; lastSolid = ch
            } else {
                if !inRun { inRun = true; counted = false; runStart = i }
                if !counted && (ch.isLetter || ch.isNumber) {
                    if n + 1 > cap + 1e-9 { stop = runStart; break scan }
                    n += 1; counted = true
                }
                if "。！？".contains(ch), n >= cap * 0.75 { sentence = text.index(after: i) }
                if !"\"”’』」)）".contains(ch) { lastSolid = ch }
            }
            i = text.index(after: i)
        }
        if let s = sentence { return (trimmed(text[..<s], punctuation: false), true) }
        return (trimmed(text[..<stop], punctuation: true) + "…", true)
    }

    private static func trimmed(_ s: Substring, punctuation: Bool) -> String {
        var out = s
        while let l = out.last, l.isWhitespace || (punctuation && ",;:，、；：—-(（“\"".contains(l)) { out = out.dropLast() }
        return String(out)
    }
}
