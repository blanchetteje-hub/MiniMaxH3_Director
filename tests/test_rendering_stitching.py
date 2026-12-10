import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from rendering.references import digest, file_digest, save
from rendering.stitching import accepted_clips, assemble


class StitchingTests(unittest.TestCase):
    def fixture(self, directory):
        jobs, results = [], []
        for n in range(1, 3):
            job = dict(segment=n, predecessor=jobs[-1]["id"] if jobs else None,
                       conditioning_mode="initial" if n == 1 else "append", duration=8)
            job = dict(id=digest(job), **job)
            jobs.append(job)
            path = directory / f"segment_{n:03d}.mp4"
            path.write_bytes(str(n).encode())
            results.append(dict(status="complete", job_id=job["id"], segment=n,
                                file=path.name, sha256=file_digest(path)))
        package = dict(version=1, jobs=jobs)
        state = dict(version=1, package_sha256=digest(package), results=results, pending=None)
        save(directory / "checkpoint.json", state)
        return package, state

    def test_order_and_integrity(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            package, _ = self.fixture(directory)
            clips = accepted_clips(package, directory)
            self.assertEqual([p.name for p, _ in clips], ["segment_001.mp4", "segment_002.mp4"])
            clips[1][0].write_bytes(b"changed")
            with self.assertRaises(ValueError):
                accepted_clips(package, directory)

    def test_incomplete_checkpoint_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            package, state = self.fixture(directory)
            state["results"].pop()
            save(directory / "checkpoint.json", state)
            with self.assertRaises(ValueError):
                accepted_clips(package, directory)

    def test_no_second_head_trim(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            package, _ = self.fixture(directory)
            clips = accepted_clips(package, directory)
            meta = dict(width=640, height=320, frame_rate="24/1", duration=8, has_audio=True)
            def ffmpeg(command, **kwargs):
                graph = command[command.index("-filter_complex") + 1]
                self.assertNotIn("trim=start", graph)
                self.assertIn("concat=n=2:v=1:a=1", graph)
                Path(command[-1]).write_bytes(b"final")
            with patch("rendering.stitching.probe", side_effect=[meta, meta, {**meta, "duration":16}]), patch("rendering.stitching.subprocess.run", side_effect=ffmpeg):
                result = assemble(clips, directory / "final.mp4")
            self.assertEqual(result["planned_duration"], 16)
