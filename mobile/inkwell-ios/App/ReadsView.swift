import SwiftUI
import InkwellCore

/// jm reads (2026-12-07): the morning brief as a native reader, built to
/// replace opening techmeme.com in bed. JM: "it takes me about 15 minutes to
/// wake up and that's the amount of content I want to read".
///
/// Content comes from vault-mobile `GET /brief` over the Funnel (works with
/// the VPN off), which serves the jmreads stories: the Techmeme brief written
/// by tools/jmreads-brief/techmeme_brief.py at 05:00 and the Economist brief
/// from x953. Deliberately no links: nothing to click through to. The last
/// good payload is kept on disk, so the reader opens offline too.

struct BriefStory: Decodable, Identifiable, Hashable {
    /// `key` is made by the server (a hash of title + text); the app only
    /// echoes it back. Optional so a payload cached before feedback decodes.
    struct Item: Decodable, Hashable { let title: String; let text: String; let key: String?; let vote: Int? }
    struct Section: Decodable, Hashable { let name: String; let sub: String; let rtl: Bool; let items: [Item] }
    let id: String
    let date: String
    let source: String
    let kind: String
    let title: String
    let minutes: Int?
    let sections: [Section]

    /// "Tech · Dec 7" for the chip row.
    var chip: String {
        let short = source == "Techmeme" ? "Tech" : source == "The Economist" ? "Economist" : source
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd"
        guard let d = f.date(from: date) else { return short }
        if Calendar.current.isDateInToday(d) { return short }
        let g = DateFormatter(); g.dateFormat = "MMM d"
        return short + " · " + g.string(from: d)
    }
}

@MainActor
final class ReadsStore: ObservableObject {
    @Published var stories: [BriefStory] = []
    @Published var status = "loading…"
    @Published var selected: String?
    /// Thumbs, "story|key" → 1 / -1 / 0. Server votes overlaid by unsent ones.
    @Published var votes: [String: Int] = [:]
    /// Unsent votes, latest value per item only, persisted so a vote made
    /// offline in bed reaches the ledger on the next load.
    private var pending: [String: Int] = UserDefaults.standard.dictionary(forKey: "jmreads.pendingVotes") as? [String: Int] ?? [:]
    private var flushing = false
    private var lastLoad: Date?
    static let feedbackURL = URL(string: "https://\(InkwellConfig.funnelHost):\(InkwellConfig.funnelPort)/vault/brief/feedback")!

    static let url = URL(string: "https://\(InkwellConfig.funnelHost):\(InkwellConfig.funnelPort)/vault/brief")!
    static var cacheFile: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        return dir.appendingPathComponent("jmreads-brief.json")
    }

    private struct Payload: Decodable { let stories: [BriefStory] }

    init() { if let data = try? Data(contentsOf: Self.cacheFile) { apply(data, live: false) } }

    func refreshIfStale() {
        if let t = lastLoad, Date().timeIntervalSince(t) < 600 { return }
        Task { await load() }
    }

    func vote(story: String, key: String, _ v: Int) {
        let k = story + "|" + key
        let next = votes[k] == v ? 0 : v   // tapping the lit thumb clears it
        votes[k] = next
        pending[k] = next
        savePending()
        Task { await flush() }
    }

    /// One flush at a time. An entry leaves the queue only if it still holds
    /// the value that was sent; 400/404 (item gone after a rerun) drop it,
    /// network errors and 429 keep it for the next load.
    func flush() async {
        guard !flushing else { return }
        flushing = true
        defer { flushing = false }
        for (k, v) in pending {
            let parts = k.split(separator: "|", maxSplits: 1).map(String.init)
            guard parts.count == 2 else { pending[k] = nil; continue }
            var req = URLRequest(url: Self.feedbackURL, timeoutInterval: 15)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            if let tok = InkwellConfig.bearer(for: Self.feedbackURL) { req.setValue("Bearer " + tok, forHTTPHeaderField: "Authorization") }
            req.httpBody = try? JSONSerialization.data(withJSONObject: ["story": parts[0], "key": parts[1], "vote": v])
            guard let (_, resp) = try? await URLSession.shared.data(for: req) else { break }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code == 200 || code == 400 || code == 404 {
                if pending[k] == v { pending[k] = nil }
            } else { break }
        }
        savePending()
    }

    private func savePending() { UserDefaults.standard.set(pending, forKey: "jmreads.pendingVotes") }

    func load() async {
        await flush()
        var req = URLRequest(url: Self.url, timeoutInterval: 15)
        if let tok = InkwellConfig.bearer(for: Self.url) { req.setValue("Bearer " + tok, forHTTPHeaderField: "Authorization") }
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            guard code == 200 else { offline("⚠ HTTP \(code)"); return }
            guard apply(data, live: true) else { offline("⚠ unreadable brief"); return }
            lastLoad = Date()
            let f = Self.cacheFile
            try? FileManager.default.createDirectory(at: f.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? data.write(to: f, options: .atomic)
        } catch {
            offline("⚠ " + error.localizedDescription)
        }
    }

    @discardableResult
    private func apply(_ data: Data, live: Bool) -> Bool {
        guard let p = try? JSONDecoder().decode(Payload.self, from: data) else { return false }
        stories = p.stories
        var v: [String: Int] = [:]
        for st in p.stories { for sec in st.sections { for it in sec.items {
            if let k = it.key { v[st.id + "|" + k] = it.vote ?? 0 }
        } } }
        for (k, x) in pending { v[k] = x }
        votes = v
        // Keep the reader on the story JM had open; otherwise the newest (Techmeme first).
        if selected == nil || !p.stories.contains(where: { $0.id == selected }) { selected = p.stories.first?.id }
        status = live ? "updated " + Self.stamp(Date()) : "cached"
        return true
    }

    private func offline(_ why: String) {
        if stories.isEmpty { status = why; return }
        let saved = (try? FileManager.default.attributesOfItem(atPath: Self.cacheFile.path)[.modificationDate] as? Date) ?? Date()
        status = "offline · cached " + Self.stamp(saved) + "  " + why
    }

    private static func stamp(_ d: Date) -> String {
        let f = DateFormatter()
        f.dateFormat = Calendar.current.isDateInToday(d) ? "HH:mm" : "M/d HH:mm"
        return f.string(from: d)
    }
}

struct ReadsView: View {
    @ObservedObject var store: ReadsStore
    var onSettings: () -> Void

    var body: some View {
        VStack(spacing: 0) {
            HeaderView(title: "jm reads", status: store.status, onLongPress: onSettings,
                       actionIcon: "arrow.clockwise", onAction: { Task { await store.load() } },
                       onRetry: { Task { await store.load() } })
            if store.stories.count > 1 { chips }
            if let s = store.stories.first(where: { $0.id == store.selected }) {
                // Keyed by story, so switching chips opens the new one at the top.
                ScrollView {
                    StoryBody(story: s, votes: store.votes) { key, v in store.vote(story: s.id, key: key, v) }
                }
                    .id(s.id)
                    .refreshable { await store.load() }
            } else {
                Spacer()
                Text(store.status.hasPrefix("⚠") ? "No brief yet." : "Loading…")
                    .font(.system(.body, design: .serif)).foregroundStyle(Theme.dim)
                Spacer()
            }
        }
        .background(Theme.bg)
    }

    private var chips: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(store.stories) { s in
                    let on = s.id == store.selected
                    Button { store.selected = s.id } label: {
                        Text(s.chip).font(Theme.monoSmall)
                            .padding(.horizontal, 10).padding(.vertical, 5)
                            .background(on ? Theme.accent.opacity(0.18) : Color.white.opacity(0.06), in: Capsule())
                            .foregroundStyle(on ? Theme.accent : Theme.dim)
                    }.buttonStyle(.plain)
                }
            }.padding(.horizontal, 14).padding(.bottom, 8)
        }
    }
}

/// Serif, generous leading, no links: a page, not a feed.
private struct StoryBody: View {
    let story: BriefStory
    let votes: [String: Int]
    let onVote: (String, Int) -> Void
    private let bodyFont = Font.system(size: 18, weight: .regular, design: .serif)

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(story.title).font(.system(size: 26, weight: .bold, design: .serif)).foregroundStyle(Theme.fg)
            Text([story.source, story.minutes.map { "~\($0) min" }].compactMap { $0 }.joined(separator: " · "))
                .font(Theme.monoSmall).foregroundStyle(Theme.dim).padding(.top, 4)
            ForEach(Array(story.sections.enumerated()), id: \.offset) { _, sec in
                section(sec)
            }
            Text("—  end  —").font(.system(.footnote, design: .serif)).foregroundStyle(Theme.dim)
                .frame(maxWidth: .infinity).padding(.vertical, 40)
        }
        .padding(.horizontal, 20).padding(.top, 8)
        .textSelection(.enabled)
    }

    @ViewBuilder private func section(_ sec: BriefStory.Section) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            if story.sections.count > 1 || !sec.sub.isEmpty {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(sec.name).font(.system(size: 15, weight: .bold, design: .serif))
                    Text(sec.sub).font(Theme.monoSmall).foregroundStyle(Theme.dim).lineLimit(1)
                }
                .foregroundStyle(Theme.fg).padding(.top, 28).padding(.bottom, 4)
                Divider().overlay(Theme.dim.opacity(0.4))
            }
            ForEach(Array(sec.items.enumerated()), id: \.offset) { _, it in
                VStack(alignment: .leading, spacing: 8) {
                    if !it.title.isEmpty {
                        Text(it.title).font(.system(size: 20, weight: .semibold, design: .serif)).foregroundStyle(Theme.fg)
                    }
                    ForEach(Array(paragraphs(it.text).enumerated()), id: \.offset) { _, p in
                        Text(p).font(bodyFont).lineSpacing(5).foregroundStyle(Theme.fg.opacity(0.92))
                    }
                    if let key = it.key { thumbs(key) }
                }
                .multilineTextAlignment(.leading)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 22)
            }
        }
        .environment(\.layoutDirection, sec.rtl ? .rightToLeft : .leftToRight)
    }

    /// Feedback on whether this item belongs in the brief; reviewed with
    /// tools/jmreads-brief/feedback_report.py.
    private func thumbs(_ key: String) -> some View {
        let v = votes[story.id + "|" + key] ?? 0
        return HStack(spacing: 22) {
            Button { onVote(key, 1) } label: {
                Image(systemName: v == 1 ? "hand.thumbsup.fill" : "hand.thumbsup")
                    .foregroundStyle(v == 1 ? Theme.accent : Theme.dim)
            }
            Button { onVote(key, -1) } label: {
                Image(systemName: v == -1 ? "hand.thumbsdown.fill" : "hand.thumbsdown")
                    .foregroundStyle(v == -1 ? Theme.accent : Theme.dim)
            }
        }
        .buttonStyle(.plain).font(.system(size: 15))
        .environment(\.layoutDirection, .leftToRight)
        .padding(.top, 2)
    }

    private func paragraphs(_ s: String) -> [String] {
        s.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}
