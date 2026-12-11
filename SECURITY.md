# Security

Stream SR11 is an early-stage independent project. Install only from its [GitHub releases](https://github.com/vociferousklang/stream-sr11/releases) and consult the release notes and checksum before use. No fixed security-support period or response-time commitment is currently stated.

## Reporting a vulnerability

Do not publish exploit details, credentials, private network information, real library data or safety logs in public issues.

If GitHub's private vulnerability reporting is available on the [Security tab](https://github.com/vociferousklang/stream-sr11/security), use **Report a vulnerability**. If it is not available, open a public issue containing only a non-sensitive request to establish a private reporting channel with the maintainer. Do not include vulnerability details in that request.

When a private channel is established, include the affected version, a concise description, reproduction steps using synthetic data, potential impact and any suggested mitigation.

## Security considerations

The application controls a device on the local network, uses a local helper API and stores its catalogue and user state on the Mac. Optional artwork lookups communicate with third-party metadata services. See the [privacy section](README.md#privacy-and-local-data) and [architecture overview](docs/architecture.md) for details.

Keep macOS and device firmware up to date where appropriate. The application is not currently notarised by Apple; a published checksum confirms file integrity against the provided checksum, not independent safety certification.
