"""G4: commit completed segments and resume the same submitted ComfyUI job."""
import argparse
from pathlib import Path

from rendering.references import digest, file_digest, read, save


def validate_package(package):
    """<summary>Verify append dependencies and hard cuts at location changes.</summary>"""
    if package.get("version") != 1 or not package.get("jobs"):
        raise ValueError("Expected a nonempty version-1 G2 render package")
    previous = None
    for number, job in enumerate(package["jobs"], 1):
        append = previous is not None and previous.get("location") == job.get("location")
        if (job["segment"] != number or job["predecessor"] != (previous["id"] if append else None)
                or job["conditioning_mode"] != ("append" if append else "initial")
                or digest({k:v for k,v in job.items() if k != "id"}) != job["id"]):
            raise ValueError(f"Invalid render job or predecessor chain at segment {number}")
        previous = job


def run(package, directory, renderer, *, limit=None, previous_package=None):
    validate_package(package)
    jobs = package["jobs"]
    if limit is not None and (type(limit) is not int or not 1 <= limit <= len(jobs)):
        raise ValueError("Limit must be a valid final segment number")
    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    checkpoint = directory / "checkpoint.json"
    fingerprint = digest(package)
    if checkpoint.exists():
        state = read(checkpoint)
        if state.get("version") != 1:
            raise ValueError("Unsupported render checkpoint")
        if state["package_sha256"] != fingerprint:
            if (previous_package is None or digest(previous_package) != state["package_sha256"]
                    or previous_package["director_input_sha256"] != package["director_input_sha256"]
                    or previous_package["jobs"] != jobs[:len(previous_package["jobs"])]):
                raise ValueError("Render package changed; use a new output directory")
            state["package_sha256"] = fingerprint
            save(checkpoint, state)
    else:
        state = dict(version=1, package_sha256=fingerprint, results=[], pending=None)
        save(checkpoint, state)
    results = state["results"]
    if not isinstance(results, list) or len(results) > len(jobs):
        raise ValueError("Invalid completed segment checkpoint")
    previous_video = None
    for job, result in zip(jobs, results):
        previous_video = renderer.verify(job, result, directory)
    if state["pending"] is not None:
        if len(results) == len(jobs) or state["pending"]["job_id"] != jobs[len(results)]["id"]:
            raise ValueError("Pending render does not match the next job")
    for job in jobs[len(results):limit]:
        number = job["segment"]
        graph_path = directory / f"segment_{number:03d}_workflow.json"
        pending = state["pending"]
        if pending is None:
            graph = renderer.prepare(job, previous_video if job["conditioning_mode"] == "append" else None)
            save(graph_path, graph)
            # Record submission intent before calling the server. If interrupted
            # before its ID is durable, fail closed instead of queueing twice.
            pending = dict(job_id=job["id"], graph_sha256=file_digest(graph_path),
                           prompt_id=None)
            state["pending"] = pending
            save(checkpoint, state)
            prompt_id = renderer.submit(graph)
            if not isinstance(prompt_id, str) or not prompt_id.strip():
                raise ValueError("ComfyUI did not return a prompt ID")
            pending["prompt_id"] = prompt_id
            save(checkpoint, state)
        else:
            if not graph_path.is_file() or file_digest(graph_path) != pending["graph_sha256"]:
                raise ValueError("Pending workflow changed or missing")
            graph = read(graph_path)
            if not pending["prompt_id"]:
                raise RuntimeError("Submission outcome unknown; inspect ComfyUI queue/history before recovering this checkpoint. No automatic resubmission.")
            if renderer.prompt_exists(pending["prompt_id"]):
                print(f"G4: resuming ComfyUI prompt {pending['prompt_id']}", flush=True)
            else:
                print(f"G4: orphaned ComfyUI prompt {pending['prompt_id']}; resubmitting segment {number}", flush=True)
                pending["prompt_id"] = None
                save(checkpoint, state)
                prompt_id = renderer.submit(graph)
                if not isinstance(prompt_id, str) or not prompt_id.strip():
                    raise ValueError("ComfyUI did not return a prompt ID")
                pending["prompt_id"] = prompt_id
                save(checkpoint, state)
        print(f"G3: rendering/collecting segment {number}/{len(jobs)}", flush=True)
        result = renderer.finish(job, graph, pending["prompt_id"], directory)
        previous_video = renderer.verify(job, result, directory)
        results.append(result)
        state["pending"] = None
        save(checkpoint, state)
        print(f"G4: committed segment {number}: {previous_video}", flush=True)
    return state


def main():
    import minimax as engine
    from rendering.renderer import Renderer
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", default="data/render_jobs/jobs.json")
    parser.add_argument("--output-dir", default="data/render_sequence")
    parser.add_argument("--limit", type=int, help="Stop after this absolute segment number")
    args = parser.parse_args()
    engine.configure_reference_image_overrides(args)
    engine.validate_runtime_environment()
    package = read(args.jobs)
    state = run(package, args.output_dir, Renderer(engine), limit=args.limit)
    print(f"G4: {len(state['results'])}/{len(package['jobs'])} segments committed; checkpoint: {args.output_dir}/checkpoint.json")


if __name__ == "__main__":
    main()
