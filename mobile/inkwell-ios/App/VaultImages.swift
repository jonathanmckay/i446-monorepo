import SwiftUI
import ImageIO
import CryptoKit
import VaultCore

/// Image embeds on the phone (2026-12-05: "it pasted a text link but doesn't
/// render on ios"). The note text is never changed: `![[name.png]]` stays
/// plain markdown, and the picture is drawn beside it. Bytes come from the
/// server's /asset (only images a readable note embeds, or the phone's own
/// uploads), are kept once on disk, and are decoded at display size, never
/// full resolution. At most 4 downloads run at a time, so a note with 30
/// embeds does not fire 30 requests at once. Inkwell target only
/// (dtd/janus/jmdash exclude Vault*.swift).
enum VaultEmbed {
    static let exts: Set<String> = ["jpg", "jpeg", "png", "gif", "webp", "heic"]

    /// The image name if `s` is exactly one embed, `![[name.ext]]` or
    /// `![[name.ext|300]]`; nil for notes, hidden paths and anything else.
    static func image(in s: String) -> String? {
        guard s.hasPrefix("![["), s.hasSuffix("]]"), s.count > 5 else { return nil }
        let inner = s.dropFirst(3).dropLast(2)
        guard !inner.contains("[["), !inner.contains("]]") else { return nil }
        let name = String(inner.split(separator: "|", maxSplits: 1, omittingEmptySubsequences: false).first ?? "")
            .trimmingCharacters(in: .whitespaces)
        guard valid(name) else { return nil }
        return name
    }

    /// Same rule as the server's: an image extension, no backslash, and no
    /// empty, `.` or `..` or hidden path segment.
    static func valid(_ name: String) -> Bool {
        guard !name.isEmpty, !name.contains("\\"), !name.contains("\0"),
              let ext = name.split(separator: ".").last.map({ $0.lowercased() }), exts.contains(ext) else { return false }
        return !name.split(separator: "/", omittingEmptySubsequences: false).contains { $0.isEmpty || $0.hasPrefix(".") }
    }

    /// A line that is just an embed once its list marker, quote marker or
    /// `_…_` / `*…*` emphasis is peeled off (`1. ![[x.png]]`, `> ![[x.png]]`).
    /// Embeds mid-sentence or in table cells stay text.
    static func lineImage(_ trimmed: String) -> String? {
        guard trimmed.contains("![[") else { return nil }   // cheap exit for ordinary lines
        var t = Substring(trimmed)
        while t.hasPrefix(">") { t = t.dropFirst().drop(while: { $0 == " " }) }
        if let m = t.range(of: #"^([-*+]|\d+[.)])\s+"#, options: .regularExpression) { t = t[m.upperBound...] }
        while t.count > 2, let f = t.first, f == t.last, f == "_" || f == "*" { t = t.dropFirst().dropLast() }
        return image(in: String(t).trimmingCharacters(in: .whitespaces))
    }

    /// Every image embed in `text`, first occurrence order, no repeats.
    static func images(in text: String) -> [String] {
        var out: [String] = [], seen = Set<String>()
        var rest = text[...]
        while let open = rest.range(of: "![[") {
            guard let close = rest.range(of: "]]", range: open.upperBound..<rest.endIndex) else { break }
            if let n = image(in: String(rest[open.lowerBound..<close.upperBound])), seen.insert(n).inserted { out.append(n) }
            rest = rest[close.upperBound...]
        }
        return out
    }
}

final class CGImageBox: @unchecked Sendable {
    let image: CGImage
    init(_ image: CGImage) { self.image = image }
}

/// Caps concurrent downloads.
actor DownloadGate {
    private let limit: Int
    private var running = 0
    private var waiters: [CheckedContinuation<Void, Never>] = []
    init(limit: Int) { self.limit = limit }
    func acquire() async {
        if running < limit { running += 1; return }
        await withCheckedContinuation { waiters.append($0) }   // slot handed over by release()
    }
    func release() {
        if waiters.isEmpty { running -= 1 } else { waiters.removeFirst().resume() }
    }
}

@MainActor
final class VaultImages {
    static let shared = VaultImages()

    private let api = VaultApi()
    private let gate = DownloadGate(limit: 4)
    private let memory: NSCache<NSString, CGImageBox> = {
        let c = NSCache<NSString, CGImageBox>()
        c.totalCostLimit = 64 << 20   // decoded bytes; the OS also evicts under pressure
        return c
    }()
    /// One shared fetch per (name, size). Unstructured: a view that goes away
    /// stops waiting but never cancels the fetch other views are waiting on.
    private var inflight: [String: Task<CGImageBox?, Never>] = [:]

    private init() {
        Task.detached(priority: .background) { VaultImages.prune() }
    }

    func cached(_ name: String, maxPixel: Int) -> CGImage? {
        memory.object(forKey: "\(name)@\(maxPixel)" as NSString)?.image
    }

    func load(_ name: String, note: String?, maxPixel: Int) async -> CGImage? {
        guard VaultEmbed.valid(name) else { return nil }
        let key = "\(name)@\(maxPixel)"
        if let b = memory.object(forKey: key as NSString) { return b.image }
        let task: Task<CGImageBox?, Never>
        if let t = inflight[key] {
            task = t
        } else {
            let api = self.api, gate = self.gate
            task = Task.detached(priority: .userInitiated) {
                var data = VaultImages.readDisk(name)
                if data == nil {
                    await gate.acquire()
                    data = await api.asset(name, note: note)
                    await gate.release()
                    if let d = data { VaultImages.writeDisk(name, d) }
                }
                guard let d = data, let cg = VaultImages.decode(d, maxPixel: maxPixel) else { return nil }
                return CGImageBox(cg)
            }
            inflight[key] = task
        }
        let box = await task.value
        inflight[key] = nil
        if let box { memory.setObject(box, forKey: key as NSString, cost: box.image.bytesPerRow * box.image.height) }
        return box?.image
    }

    /// A just-uploaded photo goes straight into the disk cache: no download.
    func seed(_ name: String, _ data: Data) {
        guard VaultEmbed.valid(name) else { return }
        Task.detached(priority: .utility) { VaultImages.writeDisk(name, data) }
    }

    // MARK: disk (Caches/vault-assets, sha256-named so a name never becomes a path)

    nonisolated static let dir: URL = {
        let d = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("vault-assets", isDirectory: true)
        try? FileManager.default.createDirectory(at: d, withIntermediateDirectories: true)
        return d
    }()

    nonisolated static func file(_ name: String) -> URL {
        dir.appendingPathComponent(SHA256.hash(data: Data(name.utf8)).map { String(format: "%02x", $0) }.joined())
    }
    nonisolated static func readDisk(_ name: String) -> Data? { try? Data(contentsOf: file(name)) }
    nonisolated static func writeDisk(_ name: String, _ data: Data) { try? data.write(to: file(name), options: .atomic) }

    /// Keep the disk cache under ~200 MB, oldest first. Once per launch.
    nonisolated static func prune(cap: Int = 200 << 20) {
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.fileSizeKey, .contentModificationDateKey]
        guard let files = try? fm.contentsOfDirectory(at: dir, includingPropertiesForKeys: keys) else { return }
        var items = files.compactMap { u -> (URL, Int, Date)? in
            guard let v = try? u.resourceValues(forKeys: Set(keys)) else { return nil }
            return (u, v.fileSize ?? 0, v.contentModificationDate ?? .distantPast)
        }
        var total = items.reduce(0) { $0 + $1.1 }
        guard total > cap else { return }
        items.sort { $0.2 < $1.2 }
        for (u, size, _) in items where total > cap * 3 / 4 {
            try? fm.removeItem(at: u)
            total -= size
        }
    }

    /// Decoded at display size (ImageIO thumbnail), orientation applied.
    nonisolated static func decode(_ data: Data, maxPixel: Int) -> CGImage? {
        guard let src = CGImageSourceCreateWithData(data as CFData, [kCGImageSourceShouldCache: false] as CFDictionary) else { return nil }
        let opts: [CFString: Any] = [
            kCGImageSourceCreateThumbnailFromImageAlways: true,
            kCGImageSourceThumbnailMaxPixelSize: maxPixel,
            kCGImageSourceCreateThumbnailWithTransform: true,
            kCGImageSourceShouldCacheImmediately: true,
        ]
        return CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary)
    }
}

/// One embedded image. `thumb` = the 64 pt square used under the editor.
/// Tap opens it full screen.
struct VaultImage: View {
    let name: String
    var note: String? = nil
    var maxPixel = 1200
    var thumb = false
    @State private var image: CGImage? = nil
    @State private var failed = false
    @State private var full = false

    var body: some View {
        Group {
            if let image {
                if thumb {
                    Image(decorative: image, scale: 1).resizable().scaledToFill()
                        .frame(width: 64, height: 64).clipShape(RoundedRectangle(cornerRadius: 6))
                } else {
                    Image(decorative: image, scale: 1).resizable().scaledToFit()
                        .frame(maxWidth: .infinity, maxHeight: 420, alignment: .leading)
                }
            } else {
                placeholder
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { if image != nil { full = true } }
        .task(id: name) {
            if let c = VaultImages.shared.cached(name, maxPixel: maxPixel) { image = c; return }
            let got = await VaultImages.shared.load(name, note: note, maxPixel: maxPixel)
            if Task.isCancelled { return }
            image = got
            failed = got == nil
        }
        #if os(iOS)
        .fullScreenCover(isPresented: $full) { VaultImageViewer(name: name, note: note) }
        #else
        .sheet(isPresented: $full) { VaultImageViewer(name: name, note: note) }
        #endif
    }

    @ViewBuilder private var placeholder: some View {
        if thumb {
            RoundedRectangle(cornerRadius: 6).fill(Color(white: 0.12)).frame(width: 64, height: 64)
                .overlay(Image(systemName: failed ? "photo.badge.exclamationmark" : "photo").foregroundStyle(Theme.dim))
        } else {
            HStack(spacing: 6) {
                Image(systemName: failed ? "photo.badge.exclamationmark" : "photo")
                Text(failed ? "\(name) · not available" : name).lineLimit(1)
                if !failed { ProgressView().controlSize(.small) }
            }
            .font(Theme.monoSmall).foregroundStyle(Theme.dim)
            .padding(8).background(Color(white: 0.1)).clipShape(RoundedRectangle(cornerRadius: 6))
        }
    }
}

/// Full screen, decoded at 2048 px; tap anywhere to close.
struct VaultImageViewer: View {
    let name: String
    let note: String?
    @Environment(\.dismiss) private var dismiss
    @State private var image: CGImage? = nil

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            if let image {
                Image(decorative: image, scale: 1).resizable().scaledToFit()
            } else {
                ProgressView().tint(Theme.accent)
            }
        }
        .contentShape(Rectangle())
        .onTapGesture { dismiss() }
        .task { image = await VaultImages.shared.load(name, note: note, maxPixel: 2048) }
    }
}
