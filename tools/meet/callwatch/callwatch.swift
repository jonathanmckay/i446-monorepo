// callwatch — when was JM actually on a call? (JM 2026-12-09: "look at
// straylight and see if I was actually in a VC ... for any meeting not in
// person that will be when I truly started spending time on the meeting.")
//
// Polls CoreAudio's per-process input state (macOS 14+:
// kAudioHardwarePropertyProcessObjectList → kAudioProcessPropertyIsRunningInput)
// every POLL seconds. A call client holds the mic for the whole call, muted or
// not, so "a call app is capturing input" == "on a call". Reads only which
// process has the mic open: no audio, no camera, no screen, no TCC prompt.
//
// Writes to the Syncthing'd ~/files/i447/calls/ (Ix reads it):
//   <host>.jsonl  one line per transition {"epoch","ts","on","apps"}
//   <host>.now    heartbeat {"epoch","on","apps"} rewritten every HEARTBEAT s,
//                 so Ix can tell "no call" from "callwatch is dead/asleep".
//
// Build: swiftc -O -o callwatch callwatch.swift
// Run:   launchd com.jm.callwatch (scripts/launchd/, installed by callwatch-install)
import CoreAudio
import Foundation

let POLL: UInt32 = 3
let HEARTBEAT = 30.0
// Bundle-id prefixes of call clients. Browsers count (Meet, Teams web); d357's
// own recorder (python) and dictation never do.
let CALL_APPS = ["com.microsoft.teams", "us.zoom.", "com.google.Chrome", "com.apple.Safari",
                 "company.thebrowser.", "com.microsoft.edgemac", "com.apple.FaceTime",
                 "com.tinyspeck.slackmacgap", "com.cisco.webex", "com.webex."]

func shortHost() -> String {
    var buf = [CChar](repeating: 0, count: 256)
    gethostname(&buf, buf.count)
    return (String(cString: buf).split(separator: ".").first.map(String.init) ?? "mac").lowercased()
}
let host = shortHost()
let dir = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent("files/i447/calls")
let logURL = dir.appendingPathComponent("\(host).jsonl")
let nowURL = dir.appendingPathComponent("\(host).now")

func u32(_ obj: AudioObjectID, _ sel: AudioObjectPropertySelector) -> UInt32? {
    var addr = AudioObjectPropertyAddress(mSelector: sel, mScope: kAudioObjectPropertyScopeGlobal,
                                          mElement: kAudioObjectPropertyElementMain)
    var size = UInt32(MemoryLayout<UInt32>.size)
    var v: UInt32 = 0
    return AudioObjectGetPropertyData(obj, &addr, 0, nil, &size, &v) == noErr ? v : nil
}

func processes() -> [AudioObjectID] {
    var addr = AudioObjectPropertyAddress(mSelector: kAudioHardwarePropertyProcessObjectList,
                                          mScope: kAudioObjectPropertyScopeGlobal,
                                          mElement: kAudioObjectPropertyElementMain)
    var size: UInt32 = 0
    let sys = AudioObjectID(kAudioObjectSystemObject)
    guard AudioObjectGetPropertyDataSize(sys, &addr, 0, nil, &size) == noErr, size > 0 else { return [] }
    var ids = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    guard AudioObjectGetPropertyData(sys, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids
}

func callAppsOnMic(all: Bool = false) -> [String] {
    var out = Set<String>()
    for p in processes() {
        guard let running = u32(p, kAudioProcessPropertyIsRunningInput), running != 0
        else { continue }
        var addr = AudioObjectPropertyAddress(mSelector: kAudioProcessPropertyBundleID,
                                              mScope: kAudioObjectPropertyScopeGlobal,
                                              mElement: kAudioObjectPropertyElementMain)
        var size = UInt32(MemoryLayout<CFString?>.size)
        var cf: Unmanaged<CFString>? = nil
        guard AudioObjectGetPropertyData(p, &addr, 0, nil, &size, &cf) == noErr,
              let bid = cf?.takeRetainedValue() as String? else { continue }
        if all || CALL_APPS.contains(where: { bid.hasPrefix($0) }) { out.insert(bid.isEmpty ? "pid:\(u32(p, kAudioProcessPropertyPID) ?? 0)" : bid) }
    }
    return out.sorted()
}

func line(_ on: Bool, _ apps: [String]) -> Data {
    let now = Date()
    let iso = ISO8601DateFormatter()
    iso.timeZone = TimeZone.current
    let d: [String: Any] = ["epoch": Int(now.timeIntervalSince1970), "ts": iso.string(from: now),
                            "on": on, "apps": apps]
    return try! JSONSerialization.data(withJSONObject: d, options: [.sortedKeys])
}

func append(_ data: Data) {
    if !FileManager.default.fileExists(atPath: logURL.path) {
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
    }
    guard let h = try? FileHandle(forWritingTo: logURL) else { return }
    h.seekToEndOfFile(); h.write(data); h.write("\n".data(using: .utf8)!); try? h.close()
}

try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
if CommandLine.arguments.contains("--once") {   // debug: --once [--all]
    print(callAppsOnMic(all: CommandLine.arguments.contains("--all"))); exit(0)
}
var lastOn: Bool? = nil
var lastBeat = Date.distantPast
while true {
    let apps = callAppsOnMic()
    let on = !apps.isEmpty
    let changed = on != lastOn
    if changed {
        append(line(on, apps))
        lastOn = on
    }
    if changed || Date().timeIntervalSince(lastBeat) >= HEARTBEAT {
        try? line(on, apps).write(to: nowURL, options: .atomic)
        lastBeat = Date()
    }
    sleep(POLL)
}
