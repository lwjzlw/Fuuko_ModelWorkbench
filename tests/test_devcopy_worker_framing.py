"""Controlled stdout interleaving for the synthetic parallel dev-copy worker."""
import contextlib
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tests import devcopy_fake_worker


class DevCopyWorkerFramingTests(unittest.TestCase):
    def test_parallel_emits_keep_json_and_newline_in_one_frame(self):
        first_body = threading.Event()
        release_body = threading.Event()
        second_attempt = threading.Event()
        chunks = []

        class ObservedLock:
            def __init__(self):
                self.lock = threading.Lock()
                self.attempts = 0
                self.counter_lock = threading.Lock()

            def __enter__(self):
                with self.counter_lock:
                    self.attempts += 1
                    if self.attempts == 2:
                        second_attempt.set()
                self.lock.acquire()

            def __exit__(self, *args):
                self.lock.release()

        class SplitStdout:
            def write(self, text):
                chunks.append(text)
                if len(chunks) == 1:
                    first_body.set()
                    if not release_body.wait(5):
                        raise AssertionError('first frame was never released')
                return len(text)

            def flush(self):
                pass

        with patch.object(devcopy_fake_worker, '_OUTPUT_LOCK', ObservedLock()), \
                contextlib.redirect_stdout(SplitStdout()), ThreadPoolExecutor(2) as pool:
            first = pool.submit(devcopy_fake_worker.emit, 'delegation_request', call_id='c1')
            try:
                self.assertTrue(first_body.wait(5), 'first JSON body was not emitted')
                second = pool.submit(devcopy_fake_worker.emit, 'delegation_request', call_id='c2')
                self.assertTrue(second_attempt.wait(5), 'second emitter did not reach the frame lock')
                # Both emitters are now scheduled; the first is paused between
                # JSON and newline, and the second must not enter stdout yet.
                self.assertEqual(len(chunks), 1)
            finally:
                release_body.set()
            first.result(timeout=5)
            second.result(timeout=5)

        frames = [json.loads(line) for line in ''.join(chunks).splitlines()]
        self.assertEqual([frame['call_id'] for frame in frames], ['c1', 'c2'])
        self.assertTrue(all(frame['type'] == 'delegation_request' for frame in frames))


if __name__ == '__main__':
    unittest.main()
