"""G5: assemble committed G4 clips without rendering or LLM calls."""
import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile

from rendering.references import digest, file_digest, read, save
from rendering.sequence import validate_package


def accepted_clips(package, directory):
    validate_package(package)
    directory = Path(directory).resolve()
    state = read(directory / "checkpoint.json")
    if state.get("version") != 1 or state.get("package_sha256") != digest(package):
        raise ValueError("G4 checkpoint does not match G2 package")
    results = state["results"]
    if state["pending"] is not None or len(results) != len(package["jobs"]):
        raise ValueError("All render jobs must be committed before assembly")
    clips = []
    for job, result in zip(package["jobs"], results):
        n = job["segment"]
        name = f"segment_{n:03d}.mp4"
        if (result["status"] != "complete" or result["job_id"] != job["id"]
                or result["segment"] != n or result["file"] != name):
            raise ValueError(f"Completed segment identity mismatch: {n}")
        path = directory / name
        if not path.is_file() or file_digest(path) != result["sha256"]:
            raise ValueError(f"Completed segment missing or changed: {path}")
        duration = job["duration"]
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Invalid duration for segment {n}")
        clips.append((path, duration))
    return clips


def probe(path):
    data = json.loads(subprocess.run([
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(path)
    ], capture_output=True, text=True, check=True).stdout)
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    audio = next((s for s in data["streams"] if s["codec_type"] == "audio"), None)
    return dict(width=int(video["width"]), height=int(video["height"]),
                frame_rate=video["avg_frame_rate"], duration=float(data["format"]["duration"]),
                has_audio=audio is not None)


def assemble(clips, output):
    """Hard-cut delivered clips; trim only end padding, never Guide heads."""
    clips = [(Path(p).resolve(), float(d)) for p, d in clips]
    if not clips:
        raise ValueError("No clips to assemble")
    output = Path(output).resolve()
    if output in {p for p, _ in clips}:
        raise ValueError("Final output cannot overwrite a segment")
    output.parent.mkdir(parents=True, exist_ok=True)
    metadata = [probe(path) for path, _ in clips]
    first = metadata[0]
    for (path, duration), media in zip(clips, metadata):
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Invalid target duration: {path}")
        if (media["width"], media["height"], media["frame_rate"]) != (
                first["width"], first["height"], first["frame_rate"]):
            raise ValueError(f"Segment resolution/frame rate differs: {path}")
        if not media["has_audio"]:
            raise ValueError(f"Missing audio stream: {path}")
        numerator, denominator = map(int, media["frame_rate"].split("/"))
        if numerator <= 0 or denominator <= 0:
            raise ValueError(f"Invalid frame rate: {path}")
        if media["duration"] + denominator / numerator + 0.001 < duration:
            raise ValueError(f"Segment shorter than planned duration: {path}")
    filters = []
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for i, (path, duration) in enumerate(clips):
        command.extend(["-i", str(path)])
        filters.extend([
            f"[{i}:v:0]trim=duration={duration:.9f},setpts=PTS-STARTPTS,setsar=1,format=yuv420p[v{i}]",
            f"[{i}:a:0]atrim=duration={duration:.9f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo[a{i}]",
        ])
    filters.append("".join(f"[v{i}][a{i}]" for i in range(len(clips))) +
                   f"concat=n={len(clips)}:v=1:a=1[v][a]")
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        candidate = Path(temp) / "final.mp4"
        subprocess.run(command + [
            "-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(candidate)
        ], check=True)
        media = probe(candidate)
        target = sum(duration for _, duration in clips)
        if abs(media["duration"] - target) > 0.1 or not media["has_audio"]:
            raise ValueError(f"Unexpected stitched media: {media}; expected {target}s with audio")
        checksum = file_digest(candidate)
        os.replace(candidate, output)
    return dict(file=str(output), sha256=checksum, planned_duration=target, media=media)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", default="data/render_jobs/jobs.json")
    parser.add_argument("--sequence-dir", default="data/render_sequence")
    parser.add_argument("--output", help="Default: final.mp4 inside sequence directory")
    args = parser.parse_args()
    package = read(args.jobs)
    clips = accepted_clips(package, args.sequence_dir)
    output = Path(args.output or Path(args.sequence_dir) / "final.mp4")
    result = assemble(clips, output)
    save(output.with_suffix(".assembly.json"), {
        "version": 1, "package_sha256": digest(package),
        "segments": [{"file": str(p), "duration": d, "sha256": file_digest(p)}
                     for p, d in clips], "result": result,
    })
    print(f"G5 complete: {result['file']} ({result['media']['duration']:.3f}s)")


if __name__ == "__main__":
    main()
