import SwiftUI

/// Bottom toast. A failure keeps its retry button until tapped or replaced —
/// a vanished row plus a 2-second toast is invisible on a phone.
@MainActor
final class Toaster: ObservableObject {
    static let shared = Toaster()
    @Published var message: String? = nil
    @Published var retry: (() -> Void)? = nil
    @Published var actionLabel = "retry"
    private var dismissTask: Task<Void, Never>? = nil

    /// A retry toast stays until tapped; a plain one goes after 2.5 s.
    func show(_ msg: String, retry: (() -> Void)? = nil) {
        present(msg, label: "retry", action: retry, seconds: retry == nil ? 2.5 : nil)
    }

    /// Undo-style toast (2026-12-08, dtd delete): a button that works only
    /// while the toast is up, gone after `seconds` either way.
    func show(_ msg: String, action label: String, seconds: Double, perform: @escaping () -> Void) {
        present(msg, label: label, action: perform, seconds: seconds)
    }

    private func present(_ msg: String, label: String, action: (() -> Void)?, seconds: Double?) {
        dismissTask?.cancel()
        message = msg
        actionLabel = label
        retry = action
        if let s = seconds {
            dismissTask = Task { [weak self] in
                try? await Task.sleep(for: .seconds(s))
                if !Task.isCancelled { self?.message = nil; self?.retry = nil }
            }
        }
    }

    func dismiss() { dismissTask?.cancel(); message = nil; retry = nil }
}

struct ToastView: View {
    @ObservedObject var toaster: Toaster

    var body: some View {
        if let msg = toaster.message {
            HStack(spacing: 12) {
                Text(msg).font(Theme.monoSmall).foregroundStyle(Theme.fg).lineLimit(2)
                if let r = toaster.retry {
                    Button(toaster.actionLabel) { toaster.dismiss(); r() }
                        .font(Theme.monoSmall.bold()).foregroundStyle(Theme.accent)
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(Color(white: 0.16), in: RoundedRectangle(cornerRadius: 10))
            .padding(.horizontal, 16)
            .onTapGesture { if toaster.retry == nil { toaster.dismiss() } }
            .transition(.move(edge: .bottom).combined(with: .opacity))
            .animation(.easeOut(duration: 0.2), value: toaster.message)
        }
    }
}
