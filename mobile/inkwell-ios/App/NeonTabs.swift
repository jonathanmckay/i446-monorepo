import SwiftUI
import InkwellCore
#if canImport(WebKit) && canImport(UIKit)
import WebKit
#endif

/// The Neon tabs in janus (2026-12-12; JM's note, cut off: "Janis iOS needs to
/// show the rest of the neon views with a" — read as a tab strip, the TUI's ^T).
/// The strip is native; each sheet is the server's own page (`/neon`, drawn by
/// tools/janus/neon_mobile.py from the TUI's layout code), so a layout change
/// on Ix reaches the phone without a rebuild. Read-only.

struct NeonTab: Equatable, Identifiable {
    let name: String        // the sheet: what the server is asked for
    let label: String       // what the strip shows ("hcbi" reads "hcb")
    let color: String       // the sheet's Excel tab colour, "" when it has none
    let ink: String         // black or white, whichever reads on it
    var id: String { name }
}

@MainActor
final class NeonTabsStore: ObservableObject {
    /// The sheets, as last heard from the server (cached, so the strip is
    /// there on a cold start with the tailnet down).
    @Published var tabs: [NeonTab]
    /// nil = the janus timeline.
    @Published var selected: String? = nil
    /// Bumped by a tap on the chip already chosen: the web view is rebuilt,
    /// which is both "refresh" and "retry" after a failed load.
    @Published var reloads = 0
    private static let cacheKey = "janus_neon_tabs"

    init() { tabs = Self.decode(UserDefaults.standard.data(forKey: Self.cacheKey)) }

    static func decode(_ data: Data?) -> [NeonTab] {
        guard let data,
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let arr = obj["tabs"] as? [[String: Any]] else { return [] }
        return arr.compactMap { d in
            guard let name = d["name"] as? String, !name.isEmpty else { return nil }
            return NeonTab(name: name, label: d["label"] as? String ?? name,
                           color: d["color"] as? String ?? "", ink: d["ink"] as? String ?? "#000000")
        }
    }

    private var base: String {
        var b = InkwellConfig.janusBase
        while b.hasSuffix("/") { b.removeLast() }
        return b
    }

    func load() async {
        guard let url = URL(string: base + "/api/neon/tabs") else { return }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        guard let (data, resp) = try? await URLSession.shared.data(for: req),
              (resp as? HTTPURLResponse)?.statusCode == 200 else { return }
        let fresh = Self.decode(data)
        guard !fresh.isEmpty else { return }
        UserDefaults.standard.set(data, forKey: Self.cacheKey)
        if fresh != tabs { tabs = fresh }
        if let s = selected, !fresh.contains(where: { $0.name == s }) { selected = nil }
    }

    /// `/neon?embed=1&tab=<sheet>`. "+" is escaped by hand: URL leaves it
    /// alone and Flask reads it as a space ("i9+m5x2", "1分+1s").
    func url(for name: String) -> URL? {
        var ok = CharacterSet.urlQueryAllowed
        ok.remove(charactersIn: "+&=?#")
        let q = name.addingPercentEncoding(withAllowedCharacters: ok) ?? name
        return URL(string: base + "/neon?embed=1&tab=" + q)
    }
}

/// One scrolling line of chips: janus, then every Neon sheet. The chosen
/// sheet takes its Excel tab colour, as in the terminal's strip.
struct NeonStripView: View {
    @ObservedObject var store: NeonTabsStore

    private func chip(_ label: String, on: Bool, fill: Color, ink: Color, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(label)
                .font(Theme.monoSmall).fontWeight(on ? .bold : .regular)
                .foregroundStyle(on ? ink : Theme.dim)
                .padding(.horizontal, 9).padding(.vertical, 5)
                .background(on ? fill : Color(white: 0.19))
                .clipShape(RoundedRectangle(cornerRadius: 5))
                .padding(.vertical, 5)              // a taller touch target than the chip itself
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 5) {
                    chip("janus", on: store.selected == nil, fill: Theme.accent, ink: .black) {
                        store.selected = nil
                    }
                    ForEach(store.tabs) { t in
                        chip(t.label, on: store.selected == t.name,
                             fill: Color(hex: t.color, fallback: Color(white: 0.82)),
                             ink: t.color.isEmpty ? .black : Color(hex: t.ink, fallback: .black)) {
                            if store.selected == t.name { store.reloads += 1 } else { store.selected = t.name }
                        }
                        .id(t.name)
                    }
                }
                .padding(.horizontal, 10)
            }
            .onChange(of: store.selected) { _, s in
                if let s { withAnimation { proxy.scrollTo(s, anchor: .center) } }
            }
        }
        .background(Theme.bg)
    }
}

#if canImport(WebKit) && canImport(UIKit)
/// A bare web view on one Neon sheet. The page refreshes itself (every 60 s
/// and on coming back to the foreground) and says so when Ix is out of reach.
struct NeonWebView: UIViewRepresentable {
    let url: URL

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let v = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        v.isOpaque = false
        v.backgroundColor = .black
        v.scrollView.backgroundColor = .black
        v.scrollView.bounces = false                // the page scrolls its own grid
        v.navigationDelegate = context.coordinator
        context.coordinator.show(url, in: v)
        return v
    }

    func updateUIView(_ v: WKWebView, context: Context) {
        if context.coordinator.shown != url { context.coordinator.show(url, in: v) }
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        var shown: URL? = nil

        func show(_ url: URL, in v: WKWebView) {
            shown = url
            v.load(URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 10))
        }

        private func failed(_ v: WKWebView, _ error: Error) {
            if (error as NSError).code == NSURLErrorCancelled { return }   // a newer tab replaced this load
            let msg = error.localizedDescription
                .replacingOccurrences(of: "&", with: "&amp;").replacingOccurrences(of: "<", with: "&lt;")
            v.loadHTMLString("""
                <meta name=viewport content="width=device-width, initial-scale=1">
                <body style="background:#0a0a0f;color:#ff9800;font:13px ui-monospace,Menlo,monospace;padding:24px 14px">
                ⚠ \(msg)<br><br><span style="color:#808085">Neon tabs need the tailnet · tap the tab to retry</span>
                """, baseURL: nil)
        }

        func webView(_ v: WKWebView, didFail navigation: WKNavigation!, withError error: Error) { failed(v, error) }
        func webView(_ v: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            failed(v, error)
        }
    }
}
#else
/// macOS typecheck stand-in (README: `swiftc -typecheck ... App/*.swift`).
struct NeonWebView: View {
    let url: URL
    var body: some View { Text(url.absoluteString).font(Theme.monoSmall) }
}
#endif
