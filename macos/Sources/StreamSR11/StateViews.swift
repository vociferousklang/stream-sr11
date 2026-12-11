import SwiftUI

struct LoadingView: View {
    let message: String

    var body: some View {
        VStack(spacing: 14) {
            ProgressView()
                .controlSize(.regular)
                .rebuiltForLightOrDark()
            Text(message)
                .font(.callout)
                .foregroundStyle(.themeSecondary)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(40)
    }
}

struct BackendErrorView: View {
    let message: String

    @EnvironmentObject private var model: AppModel
    @Environment(\.openSettings) private var openSettings

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 34, weight: .light))
                .foregroundStyle(.themeSecondary)
            Text("Stream SR11 could not start")
                .font(.system(size: 20, weight: .semibold))
            Text(message)
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .textSelection(.enabled)
                .frame(maxWidth: 540)
            HStack(spacing: 10) {
                Button("Retry") {
                    model.restartBackend()
                }
                .keyboardShortcut(.defaultAction)
                Button("Open Settings") {
                    openSettings()
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(40)
    }
}

struct EmptyStateView: View {
    let title: String
    let systemImage: String
    let message: String

    var body: some View {
        ContentUnavailableView(
            title,
            systemImage: systemImage,
            description: Text(message),
        )
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

struct InlineErrorView: View {
    let message: String
    let retry: () -> Void

    var body: some View {
        VStack(spacing: 12) {
            Image(systemName: "exclamationmark.triangle")
                .font(.system(size: 24, weight: .light))
                .foregroundStyle(.themeSecondary)
            Text(message)
                .font(.callout)
                .foregroundStyle(.themeSecondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 460)
            Button("Retry", action: retry)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(32)
    }
}
