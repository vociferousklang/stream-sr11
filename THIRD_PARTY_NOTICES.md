# Other people's software in Tonearm for SR11

The app includes these parts, unchanged except that pieces it does not use are
left out. The full licence texts are in the app, under
`Contents/Resources/licenses`.

| Part | Version | Licence | Source |
|---|---|---|---|
| Python | 3.14.11 | PSF License Agreement | https://www.python.org |
| Python build and its built-in libraries (OpenSSL, SQLite, libffi, zlib, bzip2, liblzma, expat, libmpdec and others) | python-build-standalone 20261210 | Various permissive licences; OpenSSL is Apache 2.0 | https://github.com/astral-sh/python-build-standalone |
| Pillow and its image libraries | 13.0.0 | MIT-CMU; libraries under their own permissive licences | https://github.com/python-pillow/Pillow |
| Mutagen | 1.48.1 | GPL-2.0-or-later | https://github.com/quodlibet/mutagen |

The exact files and their fingerprints are in `macos/fetch_python.sh`.

Cover-art searches use MusicBrainz, the Cover Art Archive and Apple's iTunes
Search. Those services and the covers they return have their own terms and
owners. Covers are not part of this project.
