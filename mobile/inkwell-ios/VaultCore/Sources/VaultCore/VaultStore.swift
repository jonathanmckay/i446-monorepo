import Foundation
import CryptoKit

/// The phone's copy of the vault subset plus the capture outbox, in one
/// SQLite file. Reads are instant and offline; FTS5 answers search without
/// a network. All access is serialised on `queue`.
public final class VaultStore {
    public let db: VaultDB
    private let queue = DispatchQueue(label: "vault.store")

    public init(path: String) throws {
        db = try VaultDB(path: path)
        try db.exec("""
        CREATE TABLE IF NOT EXISTS files (
          path  TEXT PRIMARY KEY,
          mtime INTEGER NOT NULL,
          size  INTEGER NOT NULL,
          sha   TEXT NOT NULL,
          body  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS files_mtime ON files(mtime DESC);
        CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(path UNINDEXED, body, tokenize='unicode61 remove_diacritics 2');
        CREATE TABLE IF NOT EXISTS outbox (
          id         TEXT PRIMARY KEY,
          created_at REAL NOT NULL,
          title      TEXT NOT NULL DEFAULT '',
          body       TEXT NOT NULL,
          attempts   INTEGER NOT NULL DEFAULT 0,
          last_error TEXT,
          sent_path  TEXT
        );
        CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
        """)
        // 2026-10-20: append-in-place captures carry a target path. Older DBs
        // lack the column; ALTER fails harmlessly once it exists.
        try? db.exec("ALTER TABLE outbox ADD COLUMN target TEXT")
        try? db.exec("ALTER TABLE outbox ADD COLUMN mode TEXT")
        try? db.exec("ALTER TABLE outbox ADD COLUMN base_sha TEXT")
    }

    public static func defaultPath() -> String {
        let dir = (try? FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true))
            ?? URL(fileURLWithPath: NSTemporaryDirectory())
        return dir.appendingPathComponent("vault.sqlite").path
    }

    // MARK: meta

    public func meta(_ k: String) -> String? { queue.sync { try? db.scalarString("SELECT v FROM meta WHERE k=?", [k]) ?? nil } }
    public func setMeta(_ k: String, _ v: String?) {
        queue.sync {
            if let v = v { try? db.run("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", [k, v]) }
            else { try? db.run("DELETE FROM meta WHERE k=?", [k]) }
        }
    }

    // MARK: sync plan

    /// Full-manifest set diff against the local table.
    public func plan(_ manifest: [ManifestEntry]) throws -> SyncPlan {
        try queue.sync {
            let local = Dictionary(uniqueKeysWithValues: try db.query("SELECT path, sha FROM files") { ($0.string(0)!, $0.string(1)!) })
            var fetch: [ManifestEntry] = []
            var unchanged = 0
            var seen = Set<String>()
            for e in manifest {
                seen.insert(e.path)
                if local[e.path] == e.sha { unchanged += 1 } else { fetch.append(e) }
            }
            let del = local.keys.filter { !seen.contains($0) }.sorted()
            return SyncPlan(toFetch: fetch, toDelete: del, unchanged: unchanged)
        }
    }

    /// `local` marks text written on this phone (an edit or an optimistic
    /// append). Anything else is the server's copy arriving, and from then on
    /// a buffer may derive from it rather than from this phone's last
    /// acknowledged put, so the put lineage for the path is forgotten (unless
    /// it is the very version that ack returned). Leaving `local` off by
    /// mistake only costs the rebase; it can never cause a wrong one.
    public func upsert(_ e: ManifestEntry, body: String, sha: String, local: Bool = false) throws {
        try queue.sync {
            try db.transaction {
                if !local, let l = lineage(e.path), l.server != sha { setLineage(e.path, nil) }
                try writeFile(e, body: body, sha: sha)
            }
        }
    }

    private func writeFile(_ e: ManifestEntry, body: String, sha: String) throws {
        try db.run("INSERT INTO files(path,mtime,size,sha,body) VALUES(?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET mtime=excluded.mtime,size=excluded.size,sha=excluded.sha,body=excluded.body",
                   [e.path, e.m, e.s, sha, body])
        try db.run("DELETE FROM files_fts WHERE path=?", [e.path])
        try db.run("INSERT INTO files_fts(path, body) VALUES(?,?)", [e.path, body])
    }

    public func delete(_ paths: [String]) throws {
        guard !paths.isEmpty else { return }
        try queue.sync {
            try db.transaction {
                for p in paths {
                    try db.run("DELETE FROM files WHERE path=?", [p])
                    try db.run("DELETE FROM files_fts WHERE path=?", [p])
                }
            }
        }
    }

    // MARK: reads

    public var fileCount: Int { queue.sync { (try? db.scalarInt("SELECT count(*) FROM files")) ?? 0 } }

    public func read(_ path: String) -> String? {
        queue.sync { (try? db.scalarString("SELECT body FROM files WHERE path=?", [path])) ?? nil }
    }

    public func exists(_ path: String) -> Bool {
        queue.sync { ((try? db.scalarInt("SELECT 1 FROM files WHERE path=?", [path])) ?? 0) == 1 }
    }

    /// One level of the folder tree. `dir` is "" for the root.
    public func list(_ dir: String) -> [DirEntry] {
        let prefix = dir.isEmpty ? "" : dir + "/"
        let rows: [(String, Int)] = queue.sync {
            (try? db.query("SELECT path, mtime FROM files WHERE path LIKE ? ESCAPE '\\'", [VaultStore.likePrefix(prefix) + "%"]) { ($0.string(0)!, $0.int(1)) }) ?? []
        }
        var folders: [String: Int] = [:]
        var files: [DirEntry] = []
        for (p, m) in rows {
            let rest = String(p.dropFirst(prefix.count))
            if let slash = rest.firstIndex(of: "/") {
                let name = String(rest[..<slash])
                folders[name] = max(folders[name] ?? 0, m)
            } else {
                files.append(DirEntry(name: rest, path: p, isFolder: false, mtime: m))
            }
        }
        let f = folders.map { DirEntry(name: $0.key, path: prefix + $0.key, isFolder: true, mtime: $0.value) }
        return f.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
            + files.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    public func recent(limit: Int = 50) -> [DirEntry] {
        queue.sync {
            (try? db.query("SELECT path, mtime FROM files ORDER BY mtime DESC LIMIT ?", [limit]) {
                let p = $0.string(0)!
                return DirEntry(name: VaultStore.basename(p), path: p, isFolder: false, mtime: $0.int(1))
            }) ?? []
        }
    }

    /// FTS5 search. The query is tokenised into prefix terms so a half-typed
    /// word matches; quotes are stripped rather than passed to FTS syntax.
    public func search(_ raw: String, limit: Int = 40) -> [SearchHit] {
        let terms = raw.split(whereSeparator: { $0.isWhitespace }).map { $0.replacingOccurrences(of: "\"", with: "") }.filter { !$0.isEmpty }
        guard !terms.isEmpty else { return [] }
        let match = terms.map { "\"\($0)\"*" }.joined(separator: " ")
        return queue.sync {
            (try? db.query("SELECT path, snippet(files_fts, 1, '', '', '…', 12) FROM files_fts WHERE files_fts MATCH ? ORDER BY bm25(files_fts) LIMIT ?", [match, limit]) {
                SearchHit(path: $0.string(0)!, snippet: $0.string(1) ?? "")
            }) ?? []
        }
    }

    /// Obsidian-style resolution: a bare name matches any file whose basename
    /// (without .md) equals it, case-insensitively; a path-ish target matches
    /// by suffix. nil means "not on phone" and the UI renders a stub.
    public func resolve(wikilink target: String) -> String? {
        var t = target
        if let hash = t.firstIndex(of: "#") { t = String(t[..<hash]) }
        t = t.trimmingCharacters(in: .whitespaces)
        if t.isEmpty { return nil }
        let name = t.hasSuffix(".md") ? String(t.dropLast(3)) : t
        return queue.sync {
            if name.contains("/") {
                return (try? db.scalarString("SELECT path FROM files WHERE lower(path) = lower(?) OR lower(path) LIKE lower(?) ORDER BY length(path) LIMIT 1",
                                             [name + ".md", "%/" + VaultStore.likePrefix(name) + ".md"])) ?? nil
            }
            return (try? db.scalarString("SELECT path FROM files WHERE lower(path) = lower(?) OR lower(path) LIKE lower(?) ORDER BY length(path) LIMIT 1",
                                         [name + ".md", "%/" + VaultStore.likePrefix(name) + ".md"])) ?? nil
        }
    }

    // MARK: outbox

    public func enqueue(_ c: Capture) throws {
        try queue.sync {
            // A full-text put supersedes any unsent put for the same file:
            // only the newest text needs to reach the server.
            var base = c.baseSha
            if c.mode == "put", let t = c.target {
                try db.run("DELETE FROM outbox WHERE sent_path IS NULL AND mode='put' AND target=?", [t])
                // The editor keeps the base it opened with while the user keeps
                // typing (it adopts only when clean). If that base is one this
                // phone's own acknowledged puts have since replaced, the text
                // derives from the last of them: name that one (2026-12-16).
                if let l = lineage(t), base.map({ $0.isEmpty || l.from.contains($0) }) ?? true { base = l.to }
            }
            try db.run("INSERT INTO outbox(id,created_at,title,body,attempts,last_error,sent_path,target,mode,base_sha) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       [c.id, c.createdAt.timeIntervalSince1970, c.title, c.body, c.attempts, c.lastError, c.sentPath, c.target, c.mode, base])
        }
    }

    // MARK: put lineage

    /// Per file, in `meta` (no schema change): the bases this phone's
    /// acknowledged puts were sent with (`from`), the sha of the last text the
    /// server acknowledged (`to`), and the sha the server answered with
    /// (`server`; differs from `to` when it merged or filtered).
    private struct PutLineage: Codable { var from: [String]; var to: String; var server: String? }
    private static func lineageKey(_ path: String) -> String { "put_lineage:" + path }

    /// Call inside `queue`.
    private func lineage(_ path: String) -> PutLineage? {
        guard let v = (try? db.scalarString("SELECT v FROM meta WHERE k=?", [VaultStore.lineageKey(path)])) ?? nil,
              let l = try? JSONDecoder().decode(PutLineage.self, from: Data(v.utf8)) else { return nil }
        return l
    }

    /// Call inside `queue`.
    private func setLineage(_ path: String, _ l: PutLineage?) {
        let k = VaultStore.lineageKey(path)
        if let l = l, let d = try? JSONEncoder().encode(l), let v = String(data: d, encoding: .utf8) {
            try? db.run("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", [k, v])
        } else {
            try? db.run("DELETE FROM meta WHERE k=?", [k])
        }
    }

    public static func sha256(_ text: String) -> String {
        SHA256.hash(data: Data(text.utf8)).map { String(format: "%02x", $0) }.joined()
    }

    /// The server acknowledged the full-text put `c` (2026-12-16). In one
    /// transaction: mark it sent; move every put still queued for the same
    /// file, and every later one from the same buffer (see `enqueue`), onto
    /// the text just acknowledged; and adopt the server's reply when nothing
    /// newer is queued. The new base is the sha of the text AS SENT, which is
    /// what the queued text derives from: equal to the server's sha when the
    /// put landed as sent, and a version the server keeps a snapshot of when
    /// it merged or filtered (rebasing onto the merged sha would make the next
    /// put a plain replace and drop the desktop's lines).
    public func ackPut(_ c: Capture, path: String, sha: String?, body: String?) {
        queue.sync {
            _ = try? db.transaction {
                try db.run("UPDATE outbox SET sent_path=?, last_error=NULL WHERE id=?", [path, c.id])
                guard c.mode == "put", let t = c.target else { return }
                let sent = VaultStore.sha256(c.body)
                let base = c.baseSha ?? ""
                var from: [String] = []
                // Same chain when this put was based on it; otherwise the
                // buffer started from something else and the chain restarts.
                if let o = lineage(t), base.isEmpty || o.to == base || o.from.contains(base) { from = o.from + [o.to] }
                if !base.isEmpty { from.append(base) }
                // Never map the version being handed back for adoption: a
                // buffer that adopts it (e.g. the byte-identical cleared
                // inbox) is fresh, not a successor of the sent text.
                var seen = Set<String>([sent, sha ?? sent])
                from = Array(from.filter { seen.insert($0).inserted }.suffix(16))
                setLineage(t, PutLineage(from: from, to: sent, server: sha))
                let marks = from.map { _ in "?" }.joined(separator: ",")
                try db.run("UPDATE outbox SET base_sha=? WHERE sent_path IS NULL AND mode='put' AND target=? AND (base_sha IS NULL OR base_sha='' OR base_sha IN (\(marks)))",
                           [sent, t] + from)
                let queued = try db.scalarInt("SELECT count(*) FROM outbox WHERE sent_path IS NULL AND mode='put' AND target=?", [t])
                if queued == 0, let sha = sha, let body = body {
                    try writeFile(ManifestEntry(p: t, m: Int(Date().timeIntervalSince1970), s: body.utf8.count, h: sha), body: body, sha: sha)
                }
            }
        }
    }

    /// Files with an unsent full-text edit: the sync must not overwrite them
    /// with the server's older copy, and fetchLanding must leave them alone.
    public func pendingTargets() -> Set<String> {
        queue.sync {
            Set((try? db.query("SELECT target FROM outbox WHERE sent_path IS NULL AND mode='put' AND target IS NOT NULL") { $0.string(0) ?? "" }) ?? [])
        }
    }

    public func sha(_ path: String) -> String? {
        queue.sync { try? db.scalarString("SELECT sha FROM files WHERE path=?", [path]) ?? nil }
    }

    public func pending() -> [Capture] {
        queue.sync {
            (try? db.query("SELECT id,created_at,title,body,attempts,last_error,target,mode,base_sha FROM outbox WHERE sent_path IS NULL ORDER BY created_at") {
                Capture(id: $0.string(0)!, createdAt: Date(timeIntervalSince1970: $0.double(1)), title: $0.string(2) ?? "", body: $0.string(3) ?? "",
                        attempts: $0.int(4), lastError: $0.string(5), sentPath: nil, target: $0.string(6), mode: $0.string(7), baseSha: $0.string(8))
            }) ?? []
        }
    }

    public var pendingCount: Int { queue.sync { (try? db.scalarInt("SELECT count(*) FROM outbox WHERE sent_path IS NULL")) ?? 0 } }

    public func markSent(_ id: String, path: String) {
        queue.sync { try? db.run("UPDATE outbox SET sent_path=?, last_error=NULL WHERE id=?", [path, id]) }
    }

    public func markFailed(_ id: String, error: String) {
        queue.sync { try? db.run("UPDATE outbox SET attempts=attempts+1, last_error=? WHERE id=?", [error, id]) }
    }

    /// Everything captured on this phone, newest first, sent or not.
    public func captures(limit: Int = 100) -> [Capture] {
        queue.sync {
            (try? db.query("SELECT id,created_at,title,body,attempts,last_error,sent_path,target FROM outbox ORDER BY created_at DESC LIMIT ?", [limit]) {
                Capture(id: $0.string(0)!, createdAt: Date(timeIntervalSince1970: $0.double(1)), title: $0.string(2) ?? "", body: $0.string(3) ?? "",
                        attempts: $0.int(4), lastError: $0.string(5), sentPath: $0.string(6), target: $0.string(7))
            }) ?? []
        }
    }

    // MARK: helpers

    static func likePrefix(_ s: String) -> String {
        s.replacingOccurrences(of: "\\", with: "\\\\").replacingOccurrences(of: "%", with: "\\%").replacingOccurrences(of: "_", with: "\\_")
    }
    public static func basename(_ p: String) -> String {
        let n = p.split(separator: "/").last.map(String.init) ?? p
        return n.hasSuffix(".md") ? String(n.dropLast(3)) : n
    }
}
