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
    struct Item: Decodable, Hashable { let title: String; let text: String }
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
    private var lastLoad: Date?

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

    func load() async {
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
                ScrollView { StoryBody(story: s) }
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
                }
                .multilineTextAlignment(.leading)
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 22)
            }
        }
        .environment(\.layoutDirection, sec.rtl ? .rightToLeft : .leftToRight)
    }

    private func paragraphs(_ s: String) -> [String] {
        s.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}
