# Test fixtures

All artist, album and track names here are invented. The message structure
follows observed SR11 behaviour.

- `device-responses.json`: library pages, one status message and one artist page.
- `playback.json`: a playback exchange (select, pause, resume, next, previous, seek).
- `library-engine.json`: a small catalogue with awkward cases, such as duplicate
  names, quotation marks, non-English letters and empty fields.

Never add real library contents, home network addresses, file paths or captures.
