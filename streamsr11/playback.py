"""State from captured a202/a103 notifications; no guessed state enums."""
from copy import deepcopy
import re

from .protocol import ProtocolError

HEX8 = re.compile(rb'[0-9a-fA-F]{8}')


def progress_ms(payload):
    if not HEX8.fullmatch(payload):
        raise ProtocolError('Invalid progress payload')
    return int(payload, 16)


class PlaybackState:
    staged = None

    def __init__(self):
        self.status = {}
        self.progress_ms = None
        self.revision = 0

    def close(self):
        """Release optional native state without discarding the final snapshot."""

    def observe_status(self, raw, update, change=None):
        self.update_status(update)

    def observe_progress(self, raw, change=None):
        value = progress_ms(raw)
        self.update_progress(value)
        return value

    def update_status(self, update):
        if not update:
            return
        changed = False
        if 'song' in update:
            old = self.status.get('song', {})
            song = update['song']
            changed = any(k in song and song[k] != old.get(k) for k in ('id', 'pos_id'))
        self._merge(update, changed)

    def _merge(self, update, changed, copy_fields=deepcopy):
        if 'song' in update:
            song = update['song']
            if changed:
                self.progress_ms = None
                self.status['song'] = {}
            self.status['song'] = {**self.status.get('song', {}), **copy_fields(song)}
        self.status.update(copy_fields({k: v for k, v in update.items() if k != 'song'}))
        self.revision += 1

    def update_progress(self, value):
        self.progress_ms = value
        self.revision += 1

    def snapshot(self):
        state = self.status.get('state')
        return {'status': deepcopy(self.status), 'progress_ms': self.progress_ms,
                'playback': {0: 'playing', 1: 'paused'}.get(state, 'unknown'),
                'revision': self.revision}
