import Foundation

/// One JSON round-trip to Ix. Never throws: transport failures come back as
/// .error so every caller renders them (inline in the header, not only a
/// toast — a wedged tailnet otherwise looks like an empty day).
public enum ApiResult {
    case ok(JSON)
    case error(String)
}

/// What became of one request. `ok`: the server did it. `refused`: the server
/// answered its own JSON with ok=false, and sending the same thing again
/// would get the same answer. `unknown`: no verdict; the request may or may
/// not have reached the server (transport error, timeout, a non-JSON reply),
/// or the server asked for a retry. `status` is the HTTP code, 0 when no
/// reply came back at all.
public enum Verdict {
    case ok(JSON)
    case refused(String)
    case unknown(String, status: Int)

    /// The two-way reading every older caller uses.
    public var result: ApiResult {
        switch self {
        case .ok(let j): return .ok(j)
        case .refused(let m), .unknown(let m, _): return .error(m)
        }
    }
}

public final class Api {
    private let session: URLSession

    /// Tests inject a configuration whose protocolClasses stub the network.
    public init(configuration: URLSessionConfiguration? = nil) {
        let cfg = configuration ?? URLSessionConfiguration.ephemeral
        // /api/done and /api/log run did-fast.py (Todoist + Neon over ssh) —
        // several seconds on a good day. Reads must outlast that.
        cfg.timeoutIntervalForRequest = 45
        cfg.timeoutIntervalForResource = 60
        cfg.waitsForConnectivity = false
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: cfg)
    }

    public func get(_ url: String) async -> ApiResult {
        guard let u = URL(string: url) else { return .error("bad url: \(url)") }
        return await run(URLRequest(url: u))
    }

    public func post(_ url: String, _ body: [String: Any]) async -> ApiResult {
        guard let u = URL(string: url) else { return .error("bad url: \(url)") }
        var req = URLRequest(url: u)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return .error("bad body") }
        req.httpBody = data
        return await run(req)
    }

    private func run(_ request: URLRequest) async -> ApiResult {
        await verdict(request).result
    }

    /// A POST whose outcome is told apart three ways (2026-12-29, replay of
    /// queued writes): the server did it, the server refused it, or nobody
    /// can say (see `Verdict`). `timeout` shortens the request timeout for a
    /// reachability probe.
    public func postVerdict(_ url: String, _ body: [String: Any]) async -> Verdict {
        guard let u = URL(string: url) else { return .refused("bad url: \(url)") }
        var req = URLRequest(url: u)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        guard let data = try? JSONSerialization.data(withJSONObject: body) else { return .refused("bad body") }
        req.httpBody = data
        return await verdict(req)
    }

    public func getVerdict(_ url: String, timeout: TimeInterval? = nil) async -> Verdict {
        guard let u = URL(string: url) else { return .refused("bad url: \(url)") }
        var req = URLRequest(url: u)
        if let timeout { req.timeoutInterval = timeout }
        return await verdict(req)
    }

    private func verdict(_ request: URLRequest) async -> Verdict {
        var req = request
        if let u = req.url, let token = InkwellConfig.bearer(for: u) {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        do {
            let (data, resp) = try await session.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            return Api.verdict(data: data, status: code)
        } catch {
            return .unknown(Api.describe(error), status: 0)
        }
    }

    /// The same reading as `classify`, with "no verdict" kept apart from a
    /// refusal. No verdict = the reply is not the app's own JSON (a gateway
    /// page, a captive portal, a crash page), or the server said `retry`.
    public static func verdict(data: Data, status: Int) -> Verdict {
        guard let json = JSON.parse(data), json.dict != nil else {
            return .unknown("HTTP \(status): not JSON", status: status)
        }
        let httpOk = (200..<300).contains(status)
        if !json.bool("ok", httpOk) {
            let e = json.string("error")
            let m = e.isEmpty ? "HTTP \(status)" : e
            return json.bool("retry") ? .unknown(m, status: status) : .refused(m)
        }
        return .ok(json)
    }

    /// Flask handlers answer {ok:false, error:...} with 4xx/5xx AND sometimes
    /// with 200; trust the body's own verdict first.
    public static func classify(data: Data, status: Int) -> ApiResult {
        guard let json = JSON.parse(data), json.dict != nil else { return .error("HTTP \(status): not JSON") }
        let httpOk = (200..<300).contains(status)
        if !json.bool("ok", httpOk) {
            let e = json.string("error")
            return .error(e.isEmpty ? "HTTP \(status)" : e)
        }
        return .ok(json)
    }

    static func describe(_ error: Error) -> String {
        let e = error as NSError
        switch e.code {
        case NSURLErrorTimedOut: return "timed out"
        case NSURLErrorCannotConnectToHost, NSURLErrorCannotFindHost: return "unreachable (tailnet down?)"
        case NSURLErrorNotConnectedToInternet, NSURLErrorDataNotAllowed,
             NSURLErrorInternationalRoamingOff: return "offline"
        default: return e.localizedDescription
        }
    }
}
