# Contributing to Stream SR11

Feedback, reproducible bug reports and focused improvements are welcome.

## Before starting

- Check [existing issues](https://github.com/vociferousklang/stream-sr11/issues) and the README's known limitations.
- For a substantial feature or protocol change, discuss the intended scope in an issue first.
- Work on a separate branch and open a pull request. Keep unrelated changes out of the same PR.
- Do not modify or redistribute FiiO firmware as part of this project.

## Development

Use the setup and build instructions in [README.md](README.md#building-from-source). Run the Python and Swift suites described under [Development and testing](README.md#development-and-testing). The simulated SR11 can exercise catalogue discovery without hardware; the simulated DLNA server and renderer can exercise the network music interface.

Include regression tests for behaviour changes where practical. For hardware-specific changes, describe the device and firmware tested and clearly distinguish simulated from real-device results.

## Privacy and fixtures

Use invented library data, as in [tests/fixtures](tests/fixtures/README.md). Do not commit real music libraries, device identifiers, private IP addresses, personal paths, safety logs, credentials or raw network captures. Redact diagnostic information before including it in a public issue or PR.

## Pull requests

Describe the purpose, scope, verification performed and any remaining limitations. Keep documentation consistent with actual behaviour. Avoid claims of support for untested configurations.

By submitting a contribution, you agree that it may be distributed under the project's [GPL-3.0-or-later licence](LICENSE).

For suspected security vulnerabilities, follow [SECURITY.md](SECURITY.md) rather than posting sensitive details publicly.

### Intellectual property and interoperability

Stream SR11 is an independently developed interoperability application.

Contributions must consist of original work or material distributed under licences compatible with the project's licence.

Do not submit proprietary firmware, application binaries, decompiled source code, copyrighted manufacturer assets or other material for which you do not have appropriate redistribution rights.

Protocol implementations should be independently written and limited to the functionality necessary to achieve interoperability.

Contributors must identify applicable third-party licences and retain required copyright notices and acknowledgements.
