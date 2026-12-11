import SwiftUI
import StreamSR11Core

enum TATheme {
    static let pagePadding: CGFloat = 28
    static let gridSpacing: CGFloat = 22
    static let cardRadius: CGFloat = 9
    static let minCard: CGFloat = 168
    static let maxCard: CGFloat = 238
}

struct SectionHeader: View {
    let title: String
    var subtitle: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(title)
                .font(.system(size: 21, weight: .semibold))
            if let subtitle {
                Text(subtitle)
                    .font(.subheadline)
                    .foregroundStyle(.secondary)
            }
        }
    }
}

struct StatCard: View {
    let title: String
    let value: String
    let systemImage: String

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label(title, systemImage: systemImage)
                .font(.subheadline)
                .foregroundStyle(.secondary)
            Text(value)
                .font(.system(size: 27, weight: .semibold, design: .rounded))
                .monospacedDigit()
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 10, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 10, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        )
    }
}

struct DetailCard<Content: View>: View {
    @ViewBuilder var content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            content
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(18)
        .background(Color(nsColor: .controlBackgroundColor))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .overlay(
            RoundedRectangle(cornerRadius: 12, style: .continuous)
                .stroke(.quaternary, lineWidth: 1)
        )
    }
}

struct FormatBadge: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.system(size: 10, weight: .medium))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(Color(nsColor: .controlBackgroundColor))
            .clipShape(Capsule())
            .overlay(Capsule().stroke(.quaternary, lineWidth: 1))
    }
}

/// Labelled facts in as many columns as fit.
struct FactGrid: View {
    let facts: [TechnicalFact]

    var body: some View {
        LazyVGrid(
            columns: [GridItem(.adaptive(minimum: 110), spacing: 14, alignment: .topLeading)],
            alignment: .leading, spacing: 10,
        ) {
            ForEach(facts, id: \.label) { fact in
                VStack(alignment: .leading, spacing: 2) {
                    Text(fact.label)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                    Text(fact.value)
                        .font(.system(size: 12))
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }
}

struct TechnicalSummaryCard: View {
    let summary: AlbumTechnicalSummary

    var body: some View {
        DetailCard {
            HStack(alignment: .firstTextBaseline) {
                Text("Technical summary")
                    .font(.system(size: 13, weight: .semibold))
                Spacer()
                if summary.knownCount > 0, !summary.isComplete {
                    Text("From \(summary.knownCount) of \(summary.trackCount) songs played so far")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            if summary.facts.isEmpty {
                Text("Nothing known yet. Each song's details are saved the first time you play it.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
            } else {
                FactGrid(facts: summary.facts)
            }
        }
    }
}
