"""G3: execute one immutable render job, without story or LLM orchestration."""
import json
import math
from pathlib import Path
import shutil
import subprocess
import tempfile
import os
import time

from rendering.references import file_digest, digest, save
from rendering.workflows import materialize


def probe(path, engine):
    path = Path(path)
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"Missing or empty video: {path}")
    width, height = engine.get_video_resolution(str(path))
    frames = engine.get_video_frame_count(str(path))
    info = json.loads(subprocess.run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type",
        "-of", "json", str(path)
    ], capture_output=True, text=True, check=True).stdout)
    duration = float(info["format"]["duration"])
    if min(width, height, frames) <= 0 or not math.isfinite(duration) or duration <= 0:
        raise ValueError(f"Invalid video metadata: {path}")
    return dict(width=width, height=height, frame_count=frames, duration=duration,
                has_audio=any(s["codec_type"] == "audio" for s in info["streams"]))


def verify_result(job, result, directory, engine):
    if result["job_id"] != job["id"] or result["segment"] != job["segment"]:
        raise ValueError("RenderResult identity mismatch")
    if result["status"] != "complete" or not result["prompt_id"]:
        raise ValueError("Invalid completed RenderResult")
    name = f"segment_{job['segment']:03d}.mp4"
    if result["file"] != name:
        raise ValueError("Unexpected completed media filename")
    path = Path(directory) / name
    if not path.is_file() or file_digest(path) != result["sha256"]:
        raise ValueError(f"Completed video changed or missing: {path}")
    if probe(path, engine) != result["media"]:
        raise ValueError("Completed media metadata mismatch")
    return path.resolve()


class Renderer:
    def __init__(self, engine):
        self.engine = engine

    def prepare(self, job, previous_video):
        return materialize(job, self.engine, previous_video=previous_video)

    def submit(self, graph):
        return self.engine.queue_workflow(graph, max_retries=1)

    def prompt_exists(self, prompt_id):
        return self.engine.comfy_prompt_exists(prompt_id)

    def finish(self, job, graph, prompt_id, directory):
        """Collect an already submitted job. Never submit another job here."""
        e = self.engine
        directory = Path(directory).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        raw = Path(e.get_video_path(e.wait_for_completion(prompt_id), graph)).resolve()
        # Existing native Guide media handling is retained; accepted prompt
        # timestamps are untouched. Keep original GPU output for inspection.
        delivered = raw
        if job["conditioning_mode"] == "append":
            delivered = Path(e.postprocess_guided_append_video(
                str(raw), job["segment"], job["duration"])).resolve()
        destination = directory / f"segment_{job['segment']:03d}.mp4"
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            candidate = Path(temp) / "clip.mp4"
            shutil.copyfile(delivered, candidate)
            media = probe(candidate, e)
            checksum = file_digest(candidate)
            os.replace(candidate, destination)
        return dict(status="complete", job_id=job["id"], segment=job["segment"],
                    prompt_id=prompt_id, file=destination.name, sha256=checksum,
                    media=media, raw_video=str(raw),
                    collection_seconds=round(time.monotonic()-started, 3))

    def verify(self, job, result, directory):
        return verify_result(job, result, directory, self.engine)
