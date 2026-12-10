import unittest

from streamsr11.uncertainty import (
    CommandKind,
    CommandUncertaintyLedger,
    IntentState,
    ReconciliationDecision,
)


class FakeClock:
    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value

    def advance(self, seconds):
        self.value += seconds


class UncertaintyLedgerTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.wall = FakeClock(1000.0)
        counter = iter(range(1, 100))
        self.ledger = CommandUncertaintyLedger(
            clock=self.clock, wall_clock=self.wall,
            id_factory=lambda: f'intent-{next(counter)}',
        )

    def test_rejected_before_send_does_not_block(self):
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'select track')
        state = self.ledger.mark_rejected_before_send(intent, 'preflight mismatch')
        self.assertEqual(state.state, IntentState.REJECTED_BEFORE_SEND)
        self.assertFalse(self.ledger.has_blocking_uncertainty())
        self.assertTrue(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))

    def test_transmission_possible_and_awaiting_confirmation_block(self):
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'toggle')
        possible = self.ledger.mark_attempted(intent, generation=1)
        self.assertEqual(possible.state, IntentState.TRANSMISSION_POSSIBLE)
        self.assertTrue(self.ledger.has_blocking_uncertainty())
        awaiting = self.ledger.mark_sent(intent)
        self.assertEqual(awaiting.state, IntentState.AWAITING_CONFIRMATION)
        self.assertTrue(self.ledger.has_blocking_uncertainty())
        self.assertFalse(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))
        self.assertTrue(self.ledger.may_attempt(CommandKind.READ_ONLY))
        with self.assertRaises(ValueError):
            self.ledger.reconcile(
                intent, ReconciliationDecision.EFFECT_OBSERVED, note='',
            )
        reconciled = self.ledger.reconcile(
            intent, ReconciliationDecision.EFFECT_OBSERVED,
            note='operator observed the intended pause',
        )
        self.assertEqual(reconciled.state, IntentState.RECONCILED)
        self.assertTrue(self.ledger.has_blocking_uncertainty())
        self.assertFalse(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))
        self.ledger.mark_not_required(intent)
        self.assertFalse(self.ledger.has_blocking_uncertainty())
        self.assertTrue(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))

    def test_connection_replacement_does_not_clear_uncertainty(self):
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'next')
        self.ledger.mark_attempted(intent, generation=1)
        self.ledger.note_connection_replaced(2)
        self.assertEqual(self.ledger.snapshot()[0].state,
                         IntentState.TRANSMISSION_POSSIBLE)
        self.assertFalse(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))

    def test_one_uncertain_intent_blocks_all_new_writes(self):
        first = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'first')
        self.ledger.mark_attempted(first, generation=1)
        self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'second')
        self.assertFalse(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))
        self.ledger.reconcile(
            first, ReconciliationDecision.NO_EFFECT_OBSERVED,
            note='operator confirmed no change',
        )
        self.assertFalse(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))
        self.ledger.mark_not_required(first)
        self.assertTrue(self.ledger.may_attempt(CommandKind.PLAYBACK_WRITE))

    def test_export_restore_preserves_blocking_uncertainty(self):
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'seek')
        self.ledger.mark_attempted(intent, generation=3, now=4.0)
        self.ledger.mark_sent(intent, now=5.0)
        payload = self.ledger.export_state()
        restored = CommandUncertaintyLedger.restore_state(
            payload, clock=self.clock, wall_clock=self.wall,
        )
        self.assertTrue(restored.has_blocking_uncertainty())
        self.assertEqual(restored.connection_generation, 0)
        intent_state = restored.snapshot()[0]
        self.assertEqual(intent_state.state, IntentState.AWAITING_CONFIRMATION)
        self.assertEqual(intent_state.generation, 3)
        self.assertEqual(intent_state.attempted_wall, 1000.0)
        self.assertIsNone(intent_state.attempted_at)
        self.assertIsNone(intent_state.sent_at)
        self.assertEqual(intent_state.sent_wall, 1000.0)

    def test_invalid_transitions_are_rejected(self):
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'pause')
        with self.assertRaises(ValueError):
            self.ledger.mark_uncertain(intent, 'not attempted')
        self.ledger.mark_attempted(intent)
        with self.assertRaises(ValueError):
            self.ledger.mark_rejected_before_send(intent, 'too late')
        with self.assertRaises(ValueError):
            self.ledger.mark_attempted(intent)
        self.ledger.mark_sent(intent)
        with self.assertRaises(ValueError):
            self.ledger.mark_sent(intent)
        self.assertEqual(self.ledger.snapshot()[0].attempt_count, 1)
        self.assertFalse(hasattr(self.ledger, 'replay'))

    def test_legacy_v1_uncertain_state_restores_as_uncertain(self):
        payload = self.ledger.export_state()
        intent = self.ledger.create_intent(CommandKind.PLAYBACK_WRITE, 'old')
        self.ledger.mark_attempted(intent)
        payload = self.ledger.export_state()
        payload['schema_version'] = 1
        payload['intents'][0]['state'] = 'possibly_sent_uncertain'
        restored = CommandUncertaintyLedger.restore_state(
            payload, clock=self.clock, wall_clock=self.wall,
        )
        self.assertEqual(restored.snapshot()[0].state, IntentState.UNCERTAIN)
        self.assertTrue(restored.has_blocking_uncertainty())


if __name__ == '__main__':
    unittest.main()
