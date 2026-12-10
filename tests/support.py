"""Helpers shared by several test modules."""
from pathlib import Path

from streamsr11.persistence import DurableUncertaintyStore


def initialize_journal(directory, scope='test'):
    path = Path(directory) / 'journal.json'
    store = DurableUncertaintyStore(path, scope=scope)
    store.initialize_new()
    store.startup_barrier()
    store.close()
    return path
