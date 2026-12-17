import SwiftUI
import InkwellCore

/// jm reads (2026-12-07): the morning brief as a native reader, built to
/// replace opening techmeme.com in bed. JM: "it takes me about 15 minutes to
/// wake up and that's the amount of content I want to read".
///
/// Content comes from vault-mobile `GET /brief` over the Funnel (works with
/// the VPN off), which serves the jmreads stories: the Techmeme brief written
/// by tools/jmreads-brief/techmeme_brief.py at 05:00 and the Economist brief
/// from x953. Since 2026-12-10 one vertical feed of cards, one per item
/// (JM: "I want just a newsfeed with cards"), no tabs. Links only where an
/// item carries a `url` (the poem's licensed page). The last good payload is
/// kept on disk, so the reader opens offline too.

struct BriefStory: Decodable, Identifiable, Hashable {
    /// `key` is made by the server (a hash of title + text); the app only
    /// echoes it back. Optional so a payload cached before feedback decodes.
    /// `url` is an optional link out (licensed poem pages), https only, set by the server.
    struct Item: Decodable, Hashable { let title: String; let text: String; let key: String?; let vote: Int?; let url: String? }
    struct Section: Decodable, Hashable { let name: String; let sub: String; let rtl: Bool; let items: [Item] }
    let id: String
    let date: String
    let source: String
    let kind: String
    let title: String
    let minutes: Int?
    let sections: [Section]
}

@MainActor
final class ReadsStore: ObservableObject {
    @Published var stories: [BriefStory] = []
    @Published var status = "loading…"
    /// Thumbs, "story|key" → 1 / -1 / 0. Server votes overlaid by unsent ones.
    @Published var votes: [String: Int] = [:]
    /// Visible confirmation under the thumbs, "story|key" → "saving…" /
    /// "saved · …" / "queued · offline" (2026-12-11, JM: "feedback on thumbs
    /// up / down"; the desktop page got the same on 2026-12-07).
    @Published var voteNote: [String: String] = [:]
    /// Unsent votes, latest value per item only, persisted so a vote made
    /// offline in bed reaches the ledger on the next load.
    private var pending: [String: Int] = UserDefaults.standard.dictionary(forKey: "jmreads.pendingVotes") as? [String: Int] ?? [:]
    private var flushing = false
    private var lastLoad: Date?
    /// The vocab card's story source (tools/jmreads-brief/vocab_card.py).
    /// Its "got it" is a +1 on the same feedback ledger as the thumbs.
    nonisolated static let vocabSource = "中文词汇"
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
        Platform.haptic(.key)
        voteNote[k] = "saving…"
        Task { await flush() }
    }

    /// What a saved vote does: only Techmeme picks tomorrow's stories from
    /// thumbs; every other source is read at the weekly /1hcmc review.
    private func savedNote(_ k: String, _ v: Int) -> String {
        if v == 0 { return "cleared" }
        let story = String(k.split(separator: "|", maxSplits: 1).first ?? "")
        let source = stories.first { $0.id == story }?.source
        if source == Self.vocabSource { return "saved · got it" }
        let techmeme = source == "Techmeme"
        if techmeme { return v > 0 ? "saved · more like this tomorrow" : "saved · less like this tomorrow" }
        return "saved · for the weekly review"
    }

    private func setNote(_ k: String, _ text: String, fade: Bool) {
        voteNote[k] = text
        guard fade else { return }
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 3_000_000_000)
            if self?.voteNote[k] == text { self?.voteNote[k] = nil }
        }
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
                if pending[k] == v {
                    pending[k] = nil
                    if voteNote[k] != nil { setNote(k, code == 200 ? savedNote(k, v) : "not saved · item changed", fade: true) }
                }
            } else { break }
        }
        // Whatever is still queued (offline, 429, 5xx) says so instead of "saving…" forever.
        for k in pending.keys where voteNote[k] != nil { setNote(k, "queued · sends on next load", fade: false) }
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

/// One item of one story, flattened for the feed. `voteKey` is the item key
/// the server made; votes stay keyed story.id + "|" + key.
struct ReadsCard: Identifiable {
    let id: String
    let storyID: String
    let header: String
    let rtl: Bool
    let item: BriefStory.Item
    /// A 中文词汇 word: a flashcard (word alone, reveal, got it), not an article.
    var vocab = false
}

struct ReadsDay: Identifiable {
    let id: String        // yyyy-MM-dd
    let label: String     // "K 12.10"
    let cards: [ReadsCard]
}

extension ReadsDay {
    /// Weekdays are one letter, Thursday is K (JM's style, 2026-12-06).
    static func label(_ day: String) -> String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd"
        guard let d = f.date(from: day) else { return day }
        let letters = ["S", "M", "T", "W", "K", "F", "S"]
        let g = DateFormatter(); g.dateFormat = "MM.dd"
        return letters[Calendar.current.component(.weekday, from: d) - 1] + " " + g.string(from: d)
    }

    /// Stories arrive newest day first with poem, then Techmeme, leading each
    /// day; cards keep that order, items in story order.
    static func feed(_ stories: [BriefStory]) -> [ReadsDay] {
        var days: [ReadsDay] = []
        var cur: (day: String, cards: [ReadsCard])?
        for st in stories {
            if cur?.day != st.date {
                if let c = cur, !c.cards.isEmpty { days.append(ReadsDay(id: c.day, label: label(c.day), cards: c.cards)) }
                cur = (st.date, [])
            }
            let dayLabel = label(st.date)
            for (si, sec) in st.sections.enumerated() {
                // A named section is its own outlet: the x953 brief file is
                // source "The Economist" but carries 财新 and الشرق الأوسط
                // sections, which read "The Economist · 财新" until 2026-12-11
                // (JM: "let's not call 财新 the economist").
                let head = [sec.name.isEmpty ? st.source : sec.name, dayLabel].joined(separator: " · ")
                for (ii, it) in sec.items.enumerated() {
                    cur?.cards.append(ReadsCard(id: st.id + "|" + (it.key ?? "\(si).\(ii)"), storyID: st.id,
                                                header: head, rtl: sec.rtl, item: it,
                                                vocab: st.source == ReadsStore.vocabSource))
                }
            }
        }
        if let c = cur, !c.cards.isEmpty { days.append(ReadsDay(id: c.day, label: label(c.day), cards: c.cards)) }
        return days
    }
}

struct ReadsView: View {
    @ObservedObject var store: ReadsStore
    var onSettings: () -> Void
    @Environment(\.openURL) private var openURL

    var body: some View {
        VStack(spacing: 0) {
            HeaderView(title: "jm reads", status: store.status, onLongPress: onSettings,
                       actionIcon: "arrow.clockwise", onAction: { Task { await store.load() } },
                       onRetry: { Task { await store.load() } })
            // Vocab lives in Anki, added by hand (2026-12-17, JM: "It should
            // link to it, and I should manually add words to anki"). AnkiMobile
            // answers anki://; ankimobile:// is the older x953 redirect's guess.
            HStack {
                Spacer()
                Button("📚 anki ↗") {
                    openURL(URL(string: "anki://")!) { ok in
                        if !ok { openURL(URL(string: "ankimobile://")!) }
                    }
                }
                .buttonStyle(.plain).font(Theme.monoSmall).foregroundStyle(Theme.accent)
            }
            .padding(.horizontal, 14).padding(.bottom, 6)
            if store.stories.isEmpty {
                Spacer()
                Text(store.status.hasPrefix("⚠") ? "No brief yet." : "Loading…")
                    .font(.system(.body, design: .serif)).foregroundStyle(Theme.dim)
                Spacer()
            } else {
                GeometryReader { geo in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 12) {
                        ForEach(ReadsDay.feed(store.stories)) { day in
                            dayDivider(day.label)
                            ForEach(day.cards) { card in
                                CardView(card: card, vote: card.item.key.map { store.votes[card.storyID + "|" + $0] ?? 0 },
                                         note: card.item.key.flatMap { store.voteNote[card.storyID + "|" + $0] },
                                         maxHeight: geo.size.height) { key, v in
                                    store.vote(story: card.storyID, key: key, v)
                                }
                            }
                        }
                        Text("—  end  —").font(.system(.footnote, design: .serif)).foregroundStyle(Theme.dim)
                            .frame(maxWidth: .infinity).padding(.vertical, 32)
                    }
                    .padding(.horizontal, 12).padding(.top, 4)
                }
                .refreshable { await store.load() }
                }
            }
        }
        .background(Theme.bg)
    }

    private func dayDivider(_ label: String) -> some View {
        HStack(spacing: 8) {
            Rectangle().fill(Theme.dim.opacity(0.35)).frame(height: 0.5)
            Text(label).font(Theme.monoSmall).foregroundStyle(Theme.dim).fixedSize()
            Rectangle().fill(Theme.dim.opacity(0.35)).frame(height: 0.5)
        }
        .padding(.top, 10).padding(.bottom, 2)
    }
}

/// One item: mono header, serif title, the first ~100 words, thumbs, optional
/// link. A longer item opens whole in a sheet (2026-12-17, JM: "each card
/// should be limited in length - i.e. 100 words or so, and I'd have to click
/// in for more").
private struct CardView: View {
    let card: ReadsCard
    /// nil when the item has no key (cannot be voted on).
    let vote: Int?
    /// Transient confirmation after a tap (ReadsStore.voteNote).
    let note: String?
    /// The feed's visible height. No card is taller (2026-12-11, JM: "No
    /// card in the feed should be longer than the iphone screen - If that's
    /// the case I would need to click in to get the full content"): longer
    /// content is clipped with a fade and opens whole in a sheet. Since the
    /// 100-word cut (12-17) this only catches a card of many short lines.
    var maxHeight: CGFloat = .infinity
    let onVote: (String, Int) -> Void
    @State private var contentHeight: CGFloat = 0
    @State private var showFull = false
    /// Room for the content once the button row and padding are counted.
    private var cap: CGFloat { max(160, maxHeight - 96) }
    private var overflows: Bool { contentHeight > cap + 1 }
    /// Vocab flashcard (2026-12-11, JM: "vocab cards should be the vocab by
    /// itself, and then a button for reveal and a button for getting it
    /// right"): pinyin, meaning and sentence stay hidden until revealed.
    @State private var revealed = false
    private let bodyFont = Font.system(size: 17, weight: .regular, design: .serif)

    /// A vocab card shows its answer once revealed or once marked got-it.
    private var showText: Bool { !card.vocab || revealed || vote == 1 }
    private var excerpt: (text: String, cut: Bool) { ReadsExcerpt.cut(card.item.text) }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            content(full: false)
                .fixedSize(horizontal: false, vertical: true)
                .background(GeometryReader { g in
                    Color.clear.preference(key: CardHeightKey.self, value: g.size.height)
                })
                .onPreferenceChange(CardHeightKey.self) { contentHeight = $0 }
                .frame(maxHeight: overflows ? cap : nil, alignment: .top)
                .clipped()
                .overlay(alignment: .bottom) {
                    if overflows {
                        VStack(spacing: 0) {
                            LinearGradient(colors: [Theme.bg.opacity(0), Theme.bg.opacity(0.9)],
                                           startPoint: .top, endPoint: .bottom).frame(height: 56)
                            Button { showFull = true } label: {
                                Text("more ↓").font(Theme.monoSmall).foregroundStyle(Theme.accent)
                                    .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 4)
                            }
                            .buttonStyle(.plain)
                            .background(Theme.bg.opacity(0.9))
                        }
                        .environment(\.layoutDirection, .leftToRight)
                    }
                }
            // Cut by words but not by height: the overlay's "more" is absent.
            if showText && excerpt.cut && !overflows {
                Button { showFull = true } label: {
                    Text("more ↓").font(Theme.monoSmall).foregroundStyle(Theme.accent)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 2)
                }
                .buttonStyle(.plain)
                .environment(\.layoutDirection, .leftToRight)
            }
            buttonRow
        }
        .multilineTextAlignment(.leading)
        .frame(maxWidth: .infinity, alignment: .leading)
        .environment(\.layoutDirection, card.rtl ? .rightToLeft : .leftToRight)
        .textSelection(.enabled)
        .padding(16)
        .background(Color.white.opacity(0.05), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .sheet(isPresented: $showFull) {
            FullCardView(card: card) { content(full: true) }
        }
    }

    /// Header, title and (unless a hidden vocab answer) the text: the excerpt
    /// in the feed, all of it in the sheet.
    @ViewBuilder private func content(full: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(card.header).font(Theme.monoSmall).foregroundStyle(Theme.dim).lineLimit(1)
                .environment(\.layoutDirection, .leftToRight)
                .frame(maxWidth: .infinity, alignment: .leading)  // the right edge on RTL cards
            if !card.item.title.isEmpty {
                Text(card.item.title)
                    .font(.system(size: card.vocab ? 30 : 19, weight: .semibold, design: .serif))
                    .foregroundStyle(Theme.fg)
            }
            if showText {
                ForEach(Array(paragraphs(full ? card.item.text : excerpt.text).enumerated()), id: \.offset) { _, p in
                    Text(p).font(bodyFont).lineSpacing(4).foregroundStyle(Theme.fg.opacity(0.92))
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private var buttonRow: some View {
            HStack(spacing: 22) {
                if card.vocab {
                    vocabButtons
                } else if let key = card.item.key, let v = vote { thumbs(key, v) }
                if let note {
                    Text(note).font(Theme.monoSmall).lineLimit(1)
                        .foregroundStyle(note.hasPrefix("saved") || note == "cleared" ? Theme.accent : Theme.dim)
                        .transition(.opacity)
                }
                Spacer(minLength: 0)
                if let s = card.item.url, let u = URL(string: s), u.scheme == "https" {
                    Link("open ↗", destination: u).font(Theme.monoSmall).foregroundStyle(Theme.accent)
                }
            }
            .environment(\.layoutDirection, .leftToRight)
            .padding(.top, 2)
    }

    /// Reveal (local, not saved) and got it (+1 on the feedback ledger, so it
    /// survives reloads and reaches the weekly review). Tapping a lit got-it
    /// clears it, as with the thumbs.
    @ViewBuilder private var vocabButtons: some View {
        if !showText {
            Button("reveal") { withAnimation(.easeOut(duration: 0.15)) { revealed = true } }
                .buttonStyle(.plain).font(Theme.monoSmall).foregroundStyle(Theme.accent)
        }
        if let key = card.item.key, let v = vote {
            Button { onVote(key, 1) } label: {
                Label("got it", systemImage: v == 1 ? "checkmark.circle.fill" : "checkmark.circle")
                    .foregroundStyle(v == 1 ? Theme.accent : Theme.dim)
            }
            .buttonStyle(.plain).font(Theme.monoSmall)
        }
    }

    /// Feedback on whether this item belongs in the brief; reviewed with
    /// tools/jmreads-brief/feedback_report.py.
    @ViewBuilder private func thumbs(_ key: String, _ v: Int) -> some View {
        Button { onVote(key, 1) } label: {
            Image(systemName: v == 1 ? "hand.thumbsup.fill" : "hand.thumbsup")
                .foregroundStyle(v == 1 ? Theme.accent : Theme.dim)
        }
        .buttonStyle(.plain).font(.system(size: 15))
        Button { onVote(key, -1) } label: {
            Image(systemName: v == -1 ? "hand.thumbsdown.fill" : "hand.thumbsdown")
                .foregroundStyle(v == -1 ? Theme.accent : Theme.dim)
        }
        .buttonStyle(.plain).font(.system(size: 15))
    }

    private func paragraphs(_ s: String) -> [String] {
        s.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
    }
}

private struct CardHeightKey: PreferenceKey {
    static var defaultValue: CGFloat = 0
    static func reduce(value: inout CGFloat, nextValue: () -> CGFloat) { value = max(value, nextValue()) }
}

/// A clipped card opened whole: the same content, scrollable, with a done.
private struct FullCardView<Content: View>: View {
    let card: ReadsCard
    @ViewBuilder let content: () -> Content
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Spacer()
                Button("done") { dismiss() }.font(Theme.monoSmall).foregroundStyle(Theme.accent)
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            ScrollView {
                content()
                    .multilineTextAlignment(.leading)
                    .environment(\.layoutDirection, card.rtl ? .rightToLeft : .leftToRight)
                    .textSelection(.enabled)
                    .padding(16)
            }
        }
        .background(Theme.bg)
    }
}
