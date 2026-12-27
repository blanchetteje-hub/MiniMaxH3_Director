import tempfile
import unittest
from pathlib import Path

from rendering.references import digest, file_digest, read
from rendering.sequence import run


def package():
    jobs = []
    for n in range(1, 4):
        job = dict(segment=n, predecessor=jobs[-1]["id"] if jobs else None,
                   conditioning_mode="initial" if n == 1 else "append")
        jobs.append(dict(id=digest(job), **job))
    return dict(version=1, jobs=jobs)


class Backend:
    def __init__(self, fail=None):
        self.fail = fail
        self.submissions = []
        self.predecessors = []
        self.collections = []

    def prepare(self, job, previous):
        self.predecessors.append(previous)
        return dict(segment=job["segment"])

    def submit(self, graph):
        self.submissions.append(graph["segment"])
        return str(graph["segment"])

    def prompt_exists(self, prompt_id):
        return True

    def finish(self, job, graph, prompt_id, directory):
        self.collections.append(job["segment"])
        if job["segment"] == self.fail:
            raise RuntimeError("interrupted collection")
        path = directory / f"segment_{job['segment']:03d}.mp4"
        path.write_bytes(prompt_id.encode())
        return dict(job_id=job["id"], file=path.name, sha256=file_digest(path))

    def verify(self, job, result, directory):
        path = Path(directory) / result["file"]
        if result["job_id"] != job["id"] or file_digest(path) != result["sha256"]:
            raise ValueError("bad result")
        return path


class SequenceTests(unittest.TestCase):
    def test_resume_same_submission_and_previous_video(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Backend(fail=2)
            with self.assertRaises(RuntimeError):
                run(package(), directory, first)
            saved = read(Path(directory)/"checkpoint.json")
            self.assertEqual(len(saved["results"]), 1)
            self.assertEqual(saved["pending"]["prompt_id"], "2")
            second = Backend()
            state = run(package(), directory, second)
            self.assertEqual(second.submissions, [3])
            self.assertEqual(second.collections, [2,3])
            self.assertEqual(second.predecessors[0].name, "segment_002.mp4")
            self.assertEqual(len(state["results"]), 3)

    def test_limit_and_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            first = Backend()
            self.assertEqual(len(run(package(), directory, first, limit=1)["results"]), 1)
            second = Backend()
            run(package(), directory, second)
            self.assertEqual(second.submissions, [2,3])

    def test_unknown_submission_stops_without_duplicate(self):
        class FailedSubmit(Backend):
            def submit(self, graph):
                raise RuntimeError("unknown outcome")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                run(package(), directory, FailedSubmit())
            second = Backend()
            with self.assertRaisesRegex(RuntimeError, "Submission outcome unknown"):
                run(package(), directory, second)
            self.assertEqual(second.submissions, [])

    def test_changed_media_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            run(package(), directory, Backend(), limit=1)
            (Path(directory)/"segment_001.mp4").write_bytes(b"changed")
            with self.assertRaises(ValueError):
                run(package(), directory, Backend())


    def test_orphaned_prompt_resubmits_only_pending_segment(self):
        class Orphaned(Backend):
            def prompt_exists(self, prompt_id):
                return False
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                run(package(), directory, Backend(fail=2))
            second = Orphaned()
            state = run(package(), directory, second)
            self.assertEqual(second.submissions, [2, 3])
            self.assertEqual(second.collections, [2, 3])
            self.assertEqual(len(state["results"]), 3)

    def test_unreachable_reconciliation_preserves_checkpoint(self):
        class Offline(Backend):
            def prompt_exists(self, prompt_id):
                raise RuntimeError("offline")
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                run(package(), directory, Backend(fail=2))
            path = Path(directory)/"checkpoint.json"
            original = path.read_bytes()
            second = Offline()
            with self.assertRaisesRegex(RuntimeError, "offline"):
                run(package(), directory, second)
            self.assertEqual(second.submissions, [])
            self.assertEqual(path.read_bytes(), original)
