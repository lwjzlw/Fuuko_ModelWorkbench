"""Windows process identities and job lifetimes. Only terminate processes created here."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mw_paths  # noqa: F401


@unittest.skipUnless(os.name == 'nt', 'Windows worker jobs')
class JobTests(unittest.TestCase):
    def sleeper(self):
        child = subprocess.Popen([sys.executable, '-I', '-B', '-c', 'import time;time.sleep(30)'],
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(child.wait, timeout=5)
        self.addCleanup(child.kill)
        return child

    def test_owner_reopens_after_handle_gap_and_cannot_adopt_a_sibling(self):
        from worker_job import WorkerJob
        run_id = uuid.uuid4().hex
        owner, sibling = self.sleeper(), self.sleeper()
        job = WorkerJob(run_id)
        self.addCleanup(job.close)
        job.assign(owner)
        job.close()
        with self.assertRaises(OSError):
            WorkerJob.adopt(run_id, job.identity, sibling)
        successor = WorkerJob.adopt(run_id, job.identity, owner)
        self.addCleanup(successor.close)
        successor.terminate()
        successor.terminate()
        self.assertIsNotNone(owner.poll())
        self.assertIsNone(sibling.poll())

    def test_unverified_adoption_never_terminates_an_unverified_tree(self):
        import run_journal
        from server import Workbench
        for flags in ({'job_unavailable': True}, {}):  # rejected job / older manifest
            with self.subTest(flags=flags):
                child, sibling = self.sleeper(), self.sleeper()
                process = run_journal.AdoptedProcess(child.pid, run_journal.process_started(child.pid))
                self.addCleanup(process.close)
                run = dict(flags, process=process, adopted=True)
                # Do not allow even a failing regression to run a tree kill.
                with patch.object(subprocess, 'run') as command:
                    Workbench.kill_group(None, run)
                    command.assert_not_called()
                child.wait(timeout=5)
                Workbench._confirm_cancelled_tree(run)
                self.assertTrue(run.get('tree_unsettled'))
                self.assertIsNone(sibling.poll())
