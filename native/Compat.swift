import SwiftUI

// Lets the same source build the macOS 14+ universal app and the separate
// Intel macOS 12 download. On macOS 14+ each helper calls the newer SwiftUI API
// unchanged; older systems get the closest earlier equivalent.

extension View {
    /// `onChange(of:)` that reports the old and new value on macOS 12 and later.
    @ViewBuilder func onValueChange<V: Equatable>(of value: V, _ action: @escaping (V, V) -> Void) -> some View {
        if #available(macOS 14, *) {
            onChange(of: value) { old, new in action(old, new) }
        } else {
            modifier(LegacyValueChange(value: value, action: action))
        }
    }

    /// `contentTransition(.opacity)` where available (macOS 13+); macOS 12 switches the text without a fade.
    @ViewBuilder func opacityContentTransition() -> some View {
        if #available(macOS 13, *) { contentTransition(.opacity) } else { self }
    }

    /// Arrow-key handlers for a focusable custom control. macOS 14+ only; on macOS 12
    /// these controls still respond to the mouse, and arrow keys are not handled.
    @ViewBuilder func arrowKeys(up: (() -> Void)? = nil, down: (() -> Void)? = nil,
                                left: (() -> Void)? = nil, right: (() -> Void)? = nil) -> some View {
        if #available(macOS 14, *) {
            self.onKeyPress(.upArrow) { guard let up else { return .ignored }; up(); return .handled }
                .onKeyPress(.downArrow) { guard let down else { return .ignored }; down(); return .handled }
                .onKeyPress(.leftArrow) { guard let left else { return .ignored }; left(); return .handled }
                .onKeyPress(.rightArrow) { guard let right else { return .ignored }; right(); return .handled }
        } else { self }
    }

    /// `focusEffectDisabled()` where available (macOS 14+).
    @ViewBuilder func hiddenFocusEffect() -> some View {
        if #available(macOS 14, *) { focusEffectDisabled() } else { self }
    }

    /// `scrollContentBackground(.hidden)` where available (macOS 13+).
    @ViewBuilder func hiddenScrollBackground() -> some View {
        if #available(macOS 13, *) { scrollContentBackground(.hidden) } else { self }
    }
}

private struct LegacyValueChange<V: Equatable>: ViewModifier {
    let value: V
    let action: (V, V) -> Void

    func body(content: Content) -> some View {
        // Capturing `value` keeps the value from before the change: the macOS 12/13 pattern for the old value.
        content.onChange(of: value) { [value] new in action(value, new) }
    }
}

/// `ContentUnavailableView` on macOS 14+, a matching plain layout before that.
struct EmptyStateView: View {
    let title: String
    let systemImage: String
    let description: String

    var body: some View {
        if #available(macOS 14, *) {
            ContentUnavailableView(title, systemImage: systemImage, description: Text(description))
        } else {
            VStack(spacing: 10) {
                Image(systemName: systemImage).font(.system(size: 40, weight: .light)).foregroundStyle(.secondary)
                Text(title).font(.title2.bold())
                Text(description).foregroundStyle(.secondary).multilineTextAlignment(.center)
            }.frame(maxWidth: .infinity).padding(.vertical, 40)
        }
    }
}
