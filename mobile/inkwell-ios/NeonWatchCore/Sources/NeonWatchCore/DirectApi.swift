import Foundation

/// The watch's own route to Ix: Tailscale Funnel → loopback listener in
/// tools/watch/neg1n_status.py behind lib/funnel_gate.py. The token is the
/// Apple Watch's alone (device "neg1n-applewatch" in ~/.config/neg1n/tokens.json
/// on Ix); an empty token disables every call.
public struct DirectApi {
    public enum Outcome: Equatable { case ok, failed, unknown }
    public enum FetchError: Error, Equatable { case disabled, http(Int), transport(String) }

    public let base: URL
    public let token: String
    let session: URLSession

    public init(token: String, base: URL = NeonConfig.funnelBase, session: URLSession = .shared) {
        self.base = base; self.token = token; self.session = session
    }

    public var enabled: Bool { !token.isEmpty }

    /// GET /api/watch: status + today's numbers in one round trip.
    public func fetchSnapshot(timeout: TimeInterval = 10, now: @escaping () -> Date = Date.init) async throws -> WatchSnapshot {
        let (code, data) = try await call("GET", "/api/watch", body: nil, timeout: timeout)
        guard (200..<300).contains(code) else { throw FetchError.http(code) }
        return try StatusParser.snapshot(from: data, at: now())
    }

    /// Ritual swipe or prayer tag ("ص:<ms>" / "ص:<ms>=<n>"). The server
    /// queues it and answers 202 at once (async), so a slow did-fast cannot
    /// turn a delivered request into a reported failure.
    public func complete(tag: String, timeout: TimeInterval = 6) async -> Outcome {
        await post("/api/neg1n/complete", ["tag": tag, "async": true], timeout: timeout)
    }

    /// -1g goal text; also closes the -1g ritual on Ix (Todoist + did-fast,
    /// 10-20 s).
    public func goal(text: String, timeout: TimeInterval = 25) async -> Outcome {
        await post("/api/neg1n/goal", ["text": text], timeout: timeout)
    }

    /// Reminder self-report (POST /api/watch/diag, 2026-12-12): Ix logs it so
    /// a silent wrist can be diagnosed without JM reading the Reminders screen.
    public func diag(_ fields: [String: Any], timeout: TimeInterval = 6) async -> Outcome {
        await post("/api/watch/diag", fields, timeout: timeout)
    }

    func post(_ path: String, _ json: [String: Any], timeout: TimeInterval) async -> Outcome {
        guard enabled, let body = try? JSONSerialization.data(withJSONObject: json) else { return .failed }
        do {
            let (code, _) = try await call("POST", path, body: body, timeout: timeout)
            return (200..<300).contains(code) ? .ok : .failed
        } catch let e as URLError where e.code == .timedOut || e.code == .networkConnectionLost {
            return .unknown   // may have landed: the server dedupes prayer nonces
        } catch {
            return .failed
        }
    }

    public func request(_ method: String, _ path: String, body: Data?, timeout: TimeInterval) -> URLRequest {
        var r = URLRequest(url: URL(string: base.absoluteString + path)!)
        r.httpMethod = method
        r.timeoutInterval = timeout
        r.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        if let body {
            r.httpBody = body
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
        }
        return r
    }

    func call(_ method: String, _ path: String, body: Data?, timeout: TimeInterval) async throws -> (Int, Data) {
        guard enabled else { throw FetchError.disabled }
        let (data, resp) = try await session.data(for: request(method, path, body: body, timeout: timeout))
        return ((resp as? HTTPURLResponse)?.statusCode ?? -1, data)
    }
}
