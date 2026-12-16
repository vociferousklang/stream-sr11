import unittest

from streamsr11.lifecycle import ConnectionPhase, ConnectionState


class ConnectionStateTests(unittest.TestCase):
    def test_current_generation_requires_connected_state(self):
        state = ConnectionState(
            phase=ConnectionPhase.IDENTIFIED, generation=4, identity='a599000c0301',
        )
        self.assertTrue(state.connected)
        self.assertTrue(state.is_current_generation(4))
        self.assertFalse(state.is_current_generation(3))
        released = ConnectionState(phase=ConnectionPhase.DISCONNECTED, generation=4)
        self.assertFalse(released.connected)
        self.assertFalse(released.is_current_generation(4))


if __name__ == '__main__':
    unittest.main()
