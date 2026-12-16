# Other people's software in Stream SR11

The app includes these parts, unchanged except that pieces it does not use are
left out. The full licence texts are in the app, under
`Contents/Resources/licenses`.

| Part | Version | Licence | Source |
|---|---|---|---|
| Python | 3.14.11 | PSF License Agreement | https://www.python.org |
| Python build and its built-in libraries (OpenSSL, SQLite, libffi, zlib, bzip2, liblzma, expat, libmpdec and others) | python-build-standalone 20261210 | Various permissive licences; OpenSSL is Apache 2.0 | https://github.com/astral-sh/python-build-standalone |
| Pillow and its image libraries | 13.0.0 | MIT-CMU; libraries under their own permissive licences | https://github.com/python-pillow/Pillow |
| defusedxml | 0.7.1 | PSF License Version 2 | https://github.com/tiran/defusedxml |
| Mutagen | 1.48.1 | GPL-2.0-or-later | https://github.com/quodlibet/mutagen |
| Rust standard library, compiled into the search helper `sr11-search` | Rust 1.100.1 | Apache-2.0 OR MIT; some parts under Unicode-3.0 and other permissive licences | https://www.rust-lang.org |

The exact files and their fingerprints are in `macos/fetch_python.sh`.

defusedxml, Mutagen and Pillow's Python parts are included as readable source code.

The search helper uses no Rust packages beyond Rust's own standard library. The
Rust project's full notice for that library, from the exact toolchain used for
the build, is in the app as `Rust-std-COPYRIGHT.html`.

## Source code

The source of Stream SR11 itself, including the scripts that build the app, is
at https://github.com/vociferousklang/stream-sr11. Each release has a tag with
the same version number (for example `v0.2.3`), and the source code of that tag
is what the release was built from.

The source of the other parts, for the exact versions in the app:

| Part | Source |
|---|---|
| Python 3.14.11 | https://www.python.org/ftp/python/3.14.11/Python-3.14.11.tar.xz |
| python-build-standalone 20261210 (how Python and its built-in libraries were built) | https://github.com/astral-sh/python-build-standalone/tree/20261210 |
| Pillow 13.0.0 | https://pypi.org/project/pillow/13.0.0/#files (`pillow-13.0.0.tar.gz`) |
| Pillow's image libraries (versions listed in Pillow's `.github/dependencies.json`) | https://github.com/python-pillow/Pillow/tree/13.0.0/.github |
| defusedxml 0.7.1 | https://pypi.org/project/defusedxml/0.7.1/#files (`defusedxml-0.7.1.tar.gz`) |
| Mutagen 1.48.1 | https://pypi.org/project/mutagen/1.48.1/#files (`mutagen-1.48.1.tar.gz`) |
| Rust 1.100.1 standard library | https://static.rust-lang.org/dist/rustc-1.100.1-src.tar.xz (the `library` folder) |

If any of these links stops working, ask through the project's GitHub page and
the project will provide the source.

## Acknowledgements

- This software is based in part on the work of the FreeType Team. Portions of this software are copyright © 2026 The FreeType Project (https://freetype.org). All rights reserved.
- Python includes the HACL* cryptographic code, copyright © 2016-2022 INRIA, CMU and Microsoft Corporation and © 2022-2023 HACL* Contributors, under the MIT licence (full text in `python-components.txt`).
- This software is based in part on the work of the Independent JPEG Group.
- Album information comes from MusicBrainz (https://musicbrainz.org), and covers from the Cover Art Archive (https://coverartarchive.org).
- Album introductions come from Wikipedia (https://en.wikipedia.org) under CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/). The app shows each one with a link to its article.

Cover-art searches use MusicBrainz and the Cover Art Archive. Those services and
the covers they return have their own terms and owners. Covers belong to their
copyright owners and are not part of this project: each person's app fetches
them for that person's own library.
