"""Capture-backed Tonearm for SR11 diagnostics and guarded local playback."""
import argparse
import json
import sys
from dataclasses import fields, is_dataclass
from enum import Enum
from . import __version__
from .client import identify
from .local import LocalSession
from .discovery import discover
from .library import PaginationResult


def jsonable(value):
    if is_dataclass(value):
        return {field.name: jsonable(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        '--version', action='version',
        version=f'Tonearm for SR11 {__version__}',
    )
    sub = parser.add_subparsers(dest='command', required=True)
    library_commands = ('all-songs', 'albums', 'album-tracks', 'genres', 'genre-tracks', 'artist-list')
    selection_commands = ('play', 'play-all', 'play-album', 'play-genre')
    for command in ('identify', 'artists', 'tracks', 'status', 'ready', 'storage', 'settings',
                    'toggle', 'next', 'previous', 'seek', 'watch', 'page') + selection_commands + library_commands:
        p = sub.add_parser(command)
        p.add_argument('host', help='IPv4 address of your own SR11')
        p.add_argument('--timeout', type=float, default=5.0)
        if command in ('tracks', 'play'):
            p.add_argument('artist')
        if command == 'album-tracks':
            p.add_argument('album')
        if command == 'genre-tracks':
            p.add_argument('genre')
        if command in ('play', 'ready', 'play-all', 'play-album', 'play-genre'):
            p.add_argument('--readiness-timeout', type=float, default=20.0)
        if command in selection_commands:
            if command == 'play-album':
                p.add_argument('album')
                p.add_argument('position', type=int,
                               help='Zero-based position within the freshly listed context (0..65535)')
            elif command == 'play-genre':
                p.add_argument('genre')
                p.add_argument('position', type=int,
                               help='Zero-based position within the freshly listed context (0..65535)')
            else:
                p.add_argument('position', type=int,
                               help='Zero-based position within the freshly listed context (0..65535)')
            p.add_argument('--expect-title', required=True,
                           help='Expected track title from the fresh context listing')
            p.add_argument('--expect-id', type=int,
                           help='Optional device track ID; required with --fast')
            p.add_argument('--expect-total', type=int,
                           help='Optional expected fresh catalogue total')
            p.add_argument('--fast', action='store_true',
                           help='Use targeted-page validation; requires --expect-id')
            p.add_argument('--fallback-full', action='store_true',
                           help='With --fast, explicitly fall back to full-context validation before any write')
            p.add_argument('--listing-deadline', type=float,
                           default=180.0 if command == 'play-all' else 120.0,
                           help='Overall deadline for each fresh context listing in seconds')
            p.add_argument('--page-delay', type=float, default=0.05,
                           help='Conservative delay between listing pages')
        if command == 'page':
            p.add_argument('position', type=int,
                           help='Zero-based position within the selected context')
            p.add_argument('--context', choices=('all-songs', 'artist', 'album', 'genre'),
                           required=True)
            p.add_argument('--name', help='Artist, album or genre name; required except for all-songs')
            p.add_argument('--expect-title')
            p.add_argument('--expect-id', type=int)
            p.add_argument('--deadline', type=float, default=30.0,
                           help='Bounded deadline for the single page request')
        if command == 'seek':
            p.add_argument('position_ms', type=int, help='Absolute position in milliseconds (45000 = 45 seconds)')
        if command == 'watch':
            p.add_argument('--seconds', type=float, default=5.0)
        if command in library_commands:
            p.add_argument('--deadline', type=float, default=120.0, help='Overall pagination deadline in seconds')
            p.add_argument('--page-delay', type=float, default=0.05, help='Conservative delay between pages')
    p = sub.add_parser('discover', help='Listen for multicast announcements without sending application requests')
    p.add_argument('--timeout', type=float, default=15.0)
    p.add_argument('--interface', default='0.0.0.0')
    args = parser.parse_args()
    if args.command in selection_commands:
        if args.fast and args.expect_id is None:
            parser.error('--fast requires --expect-id')
        if args.fallback_full and not args.fast:
            parser.error('--fallback-full requires --fast')
    session = None
    try:
        if args.command == 'identify':
            result = identify(args.host, timeout=args.timeout)
        elif args.command == 'discover':
            result = {'candidates': discover(args.timeout, args.interface), 'note': 'Unverified announcements; use identify to check'}
        else:
            session = LocalSession(args.host, timeout=args.timeout)
            with session:
                if args.command == 'artists':
                    result = session.artists()
                elif args.command == 'tracks':
                    result = [{'position': i, **row} for i, row in enumerate(session.tracks(args.artist))]
                elif args.command == 'status':
                    result = session.status()
                elif args.command == 'ready':
                    result = session.ensure_ready(readiness_timeout=args.readiness_timeout)
                elif args.command == 'storage':
                    result = {'storage': session.storage()}
                elif args.command == 'settings':
                    result = session.settings()
                elif args.command in ('toggle', 'next', 'previous', 'seek'):
                    result = session.control(args.command, position_ms=getattr(args, 'position_ms', None))
                elif args.command == 'watch':
                    session.status()
                    result = session.watch(args.seconds)
                elif args.command == 'all-songs':
                    result = session.all_songs(deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'albums':
                    result = session.albums(deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'album-tracks':
                    result = session.album_tracks(args.album, deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'genres':
                    result = session.genres(deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'genre-tracks':
                    result = session.genre_tracks(args.genre, deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'page':
                    if args.context == 'all-songs':
                        if args.name:
                            raise ValueError('--name is not used with --context all-songs')
                        result = session.all_songs_page(
                            args.position, expected_id=args.expect_id,
                            expected_title=args.expect_title, deadline_seconds=args.deadline,
                        )
                    elif not args.name:
                        raise ValueError('--name is required for artist, album and genre pages')
                    elif args.context == 'artist':
                        result = session.artist_tracks_page(
                            args.name, args.position, expected_id=args.expect_id,
                            expected_title=args.expect_title, deadline_seconds=args.deadline,
                        )
                    elif args.context == 'album':
                        result = session.album_tracks_page(
                            args.name, args.position, expected_id=args.expect_id,
                            expected_title=args.expect_title, deadline_seconds=args.deadline,
                        )
                    else:
                        result = session.genre_tracks_page(
                            args.name, args.position, expected_id=args.expect_id,
                            expected_title=args.expect_title, deadline_seconds=args.deadline,
                        )
                elif args.command == 'artist-list':
                    result = session.artist_list(deadline_seconds=args.deadline, page_delay=args.page_delay)
                elif args.command == 'play':
                    result = session.play(
                        args.artist, args.position, args.expect_title,
                        expected_id=args.expect_id, expected_total=args.expect_total,
                        fast=args.fast, fallback_to_full=args.fallback_full,
                        readiness_timeout=args.readiness_timeout,
                        listing_deadline=args.listing_deadline, page_delay=args.page_delay,
                    )
                elif args.command == 'play-all':
                    result = session.play_all(
                        args.position, args.expect_title,
                        expected_id=args.expect_id, expected_total=args.expect_total,
                        fast=args.fast, fallback_to_full=args.fallback_full,
                        readiness_timeout=args.readiness_timeout,
                        listing_deadline=args.listing_deadline, page_delay=args.page_delay,
                    )
                elif args.command == 'play-album':
                    result = session.play_album(
                        args.album, args.position, args.expect_title,
                        expected_id=args.expect_id, expected_total=args.expect_total,
                        fast=args.fast, fallback_to_full=args.fallback_full,
                        readiness_timeout=args.readiness_timeout,
                        listing_deadline=args.listing_deadline, page_delay=args.page_delay,
                    )
                elif args.command == 'play-genre':
                    result = session.play_genre(
                        args.genre, args.position, args.expect_title,
                        expected_id=args.expect_id, expected_total=args.expect_total,
                        fast=args.fast, fallback_to_full=args.fallback_full,
                        readiness_timeout=args.readiness_timeout,
                        listing_deadline=args.listing_deadline, page_delay=args.page_delay,
                    )
    except (OSError, ValueError, RuntimeError) as exc:
        stage = f' during {session.stage}' if session else ''
        print(f'{args.command} failed{stage}: {exc}', file=sys.stderr)
        if args.command in selection_commands:
            if session and session.selection_attempted:
                print('Playback may have changed; check device before retrying.', file=sys.stderr)
            else:
                print('No track selection command attempted.', file=sys.stderr)
        elif args.command in ('toggle', 'next', 'previous', 'seek'):
            if session and session.command_attempted:
                print('Command was attempted once; outcome is uncertain. Check playback/status before any further action. No retry was sent.', file=sys.stderr)
            else:
                print('No playback control command attempted.', file=sys.stderr)
        return 1
    print(json.dumps(jsonable(result), indent=2, ensure_ascii=False))
    if args.command == 'identify':
        return 2 if not result['matches_observed_sr11'] else 0
    if isinstance(result, PaginationResult) and not result.complete:
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
