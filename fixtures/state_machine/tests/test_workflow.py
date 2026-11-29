"""Public reproducible tests for the state_machine fixture."""

import unittest

from state_machine import InvalidTransitionError, JobState, WorkflowMachine


class TestWorkflowMachine(unittest.TestCase):
    def test_valid_lifecycle_to_succeeded(self) -> None:
        wf = WorkflowMachine("job-1", max_retries=2)
        self.assertEqual(wf.state, JobState.PENDING)

        wf.start("start-1")
        self.assertEqual(wf.state, JobState.RUNNING)
        self.assertEqual(wf.attempt, 1)

        wf.succeed("ok-1")
        self.assertEqual(wf.state, JobState.SUCCEEDED)
        self.assertEqual(len(wf.history), 2)

    def test_retry_budget_and_dead_letter_transition(self) -> None:
        wf = WorkflowMachine("job-2", max_retries=2)
        wf.start("s1")
        self.assertEqual(wf.fail("boom-1", "f1"), JobState.FAILED)

        self.assertEqual(wf.retry("r1"), JobState.RUNNING)
        self.assertEqual(wf.attempt, 2)
        self.assertEqual(wf.fail("boom-2", "f2"), JobState.FAILED)

        self.assertEqual(wf.retry("r2"), JobState.RUNNING)
        self.assertEqual(wf.attempt, 3)
        self.assertEqual(wf.fail("boom-3", "f3"), JobState.DEAD_LETTER)

    def test_repeated_operation_with_same_key_is_idempotent(self) -> None:
        wf = WorkflowMachine("job-3", max_retries=2)
        wf.start("s1")
        wf.start("s1")
        self.assertEqual(wf.attempt, 1)
        self.assertEqual(len(wf.history), 1)

        wf.fail("err", "f1")
        wf.retry("r1")
        wf.retry("r1")
        self.assertEqual(wf.attempt, 2)
        self.assertEqual(len(wf.history), 3)

    def test_terminal_states_reject_cancel_and_other_transitions(self) -> None:
        wf = WorkflowMachine("job-4", max_retries=1)
        wf.start("s1")
        wf.succeed("ok-1")

        with self.assertRaises(InvalidTransitionError):
            wf.cancel("too late", "c1")
        self.assertEqual(wf.state, JobState.SUCCEEDED)


if __name__ == "__main__":
    unittest.main()
