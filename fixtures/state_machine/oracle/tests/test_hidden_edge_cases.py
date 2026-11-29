"""Hidden edge-case tests for the state_machine fixture."""

import unittest

from state_machine import InvalidTransitionError, JobState, WorkflowMachine


class TestHiddenWorkflowEdgeCases(unittest.TestCase):
    def test_same_idempotency_key_across_different_operations_executes_distinctly(self) -> None:
        wf = WorkflowMachine("job-h1", max_retries=1)
        wf.start("shared-key")
        self.assertEqual(wf.state, JobState.RUNNING)

        wf.succeed("shared-key")
        self.assertEqual(wf.state, JobState.SUCCEEDED)
        self.assertEqual(len(wf.history), 2)

    def test_invalid_transition_does_not_mutate_attempt_or_history(self) -> None:
        wf = WorkflowMachine("job-h2", max_retries=1)
        with self.assertRaises(InvalidTransitionError):
            wf.retry("r-invalid")
        self.assertEqual(wf.attempt, 0)
        self.assertEqual(wf.state, JobState.PENDING)
        self.assertEqual(wf.history, ())

        wf.start("s1")
        wf.succeed("ok-1")
        with self.assertRaises(InvalidTransitionError):
            wf.retry("r-after-done")
        self.assertEqual(wf.attempt, 1)
        self.assertEqual(wf.state, JobState.SUCCEEDED)
        self.assertEqual(len(wf.history), 2)

    def test_dead_letter_is_terminal_against_cancel_and_retry(self) -> None:
        wf = WorkflowMachine("job-h3", max_retries=0)
        wf.start("s1")
        self.assertEqual(wf.fail("fatal", "f1"), JobState.DEAD_LETTER)

        with self.assertRaises(InvalidTransitionError):
            wf.cancel("cannot cancel dead letter", "c1")
        with self.assertRaises(InvalidTransitionError):
            wf.retry("r1")
        self.assertEqual(wf.state, JobState.DEAD_LETTER)

    def test_cancelled_idempotent_repeat_vs_new_key(self) -> None:
        wf = WorkflowMachine("job-h4", max_retries=2)
        wf.start("s1")
        wf.cancel("user abort", "c1")
        self.assertEqual(wf.cancel("user abort", "c1"), JobState.CANCELLED)
        self.assertEqual(len(wf.history), 2)

        with self.assertRaises(InvalidTransitionError):
            wf.cancel("second key", "c2")
        with self.assertRaises(InvalidTransitionError):
            wf.start("s2")


if __name__ == "__main__":
    unittest.main()
