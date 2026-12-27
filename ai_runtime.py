"""Single-file provider fallback and Strata/ComfyUI GPU manager (Python 3.10+).

Copy this file into any project: from ai_runtime import AIRuntime

provider="codex"  -> Codex, remote LLM, then local LLM
provider="remote" -> remote LLM, then local LLM
provider="local"  -> local LLM only

No Python dependencies. Codex CLI and Strata are used if selected.
GPU process management is for Linux. ComfyUI jobs are protected from interruption.

Example:
    runtime = AIRuntime(
        provider="remote",
        remote_url="http://toby:1234/v1/chat/completions",
        remote_model="qwen3.8-flash-next-iq3_s",
        local_model="qwen3.8-flash-next-iq3_s",
        strata_preset="/home/j/.config/strata/launch-presets/iq3_s-128k.json",
        strata_start="/home/j/AI/run_strata.sh",
        comfy_start="/home/j/AI/run_comfyui.sh",
    )
    result = runtime.ask("Return a JSON object", "Describe this outfit",
                         images=["outfit.png"])
    result = runtime.run_comfy(comfy_api_graph)

Set provider to "local" to skip Codex and remote completely.
The library intentionally does not rewrite your existing application workflows.
"""
from __future__ import annotations
import base64
from contextlib import contextmanager
import fcntl
import ipaddress
import json
import logging
import math
import mimetypes
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from uuid import uuid4

LOG = logging.getLogger(__name__)
_GPU_MUTEX = threading.RLock()


class AIRuntime:
    """Reusable provider router, model switcher and ComfyUI API client."""

    def __init__(self, *, provider="remote", remote_url="", remote_model="",
                 remote_key="", local_url="http://127.0.0.1:1234/v1/chat/completions",
                 local_model="", local_key="", strata_preset="", strata_exe="strata",
                 strata_start="", strata_timeout=None,
                 comfy_url="http://127.0.0.1:8188", comfy_start="", comfy_stop="",
                 codex_exe="codex", codex_model="", timeout=300, startup_timeout=240,
                 state_dir=None):
        """<summary>Configure inference providers and GPU service launchers.</summary>"""
        if provider not in ("codex", "remote", "local"):
            raise ValueError("provider must be codex, remote or local")
        if provider != "local" and not remote_url:
            raise ValueError("remote_url required for remote/codex mode")
        if not strata_preset or not Path(strata_preset).expanduser().is_absolute():
            raise ValueError("strata_preset must be an absolute file path")
        if not local_model and provider != "local":
            raise ValueError("local_model required")
        if strata_timeout is not None and (
            type(strata_timeout) not in (int, float)
            or not math.isfinite(strata_timeout)
            or strata_timeout <= 0
        ):
            raise ValueError("STRATA_TIMEOUT must be a positive number of seconds")
        if (urlsplit(local_url).hostname not in ("localhost", "127.0.0.1")
                or urlsplit(local_url).scheme != "http"):
            raise ValueError("local_url must be localhost HTTP")
        self.provider = provider
        self.remote_url, self.remote_model, self.remote_key = remote_url, remote_model, remote_key
        self._loopback_url = local_url
        self._configured_local_model = local_model
        self.local_url, self.local_model, self.local_key = local_url, local_model, local_key
        self.strata_preset = Path(strata_preset).expanduser()
        self.strata_exe = strata_exe
        self.strata_start = Path(strata_start).expanduser() if strata_start else None
        self.comfy_url = comfy_url.rstrip("/")
        self.comfy_start = Path(comfy_start).expanduser() if comfy_start else None
        self.comfy_stop = Path(comfy_stop).expanduser() if comfy_stop else None
        self.codex_exe, self.codex_model = codex_exe, codex_model
        self.timeout, self.startup_timeout = timeout, startup_timeout
        self.strata_timeout = startup_timeout if strata_timeout is None else strata_timeout
        self.state_dir = Path(state_dir).expanduser() if state_dir else Path.home() / ".ai_runtime"
        self.lock_path = self.state_dir / "gpu.lock"
        self.cooldown_file = self.state_dir / "codex_cooldown.json"
        self.strata_session_file = self.state_dir / "strata_script_session.json"
        self.comfy_process = None
        self._depth = 0
        self._mode = None

    @staticmethod
    def _http(url, *, data=None, key="", timeout=10):
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if key:
            headers["Authorization"] = "Bearer " + key
        payload = json.dumps(data).encode("utf-8") if data is not None else None
        try:
            with urlopen(Request(url, data=payload, headers=headers), timeout=timeout) as response:
                return json.loads(response.read())
        except HTTPError as error:
            detail = error.read(400).decode("utf-8", "replace")
            raise RuntimeError(f"{url}: HTTP {error.code}: {detail}") from error
        except (OSError, ValueError) as error:
            raise RuntimeError(f"{url}: {error}") from error

    @staticmethod
    def _parse(raw):
        text = raw.strip()
        if text.startswith(chr(96) * 3) or text.startswith("~~~"):
            fence = re.escape(text[:3])
            text = re.sub(r"^" + fence + r"(?:json)?\s*|\s*" + fence + r"$",
                          "", text, flags=re.I).strip()
        result = json.loads(text)
        if not isinstance(result, dict):
            raise ValueError("Provider must return one JSON object")
        return result

    def _completion(self, url, model, key, system, prompt, images, temperature):
        if not model:
            raise ValueError("model required")
        parts = [{"type": "text", "text": prompt}]
        for filename in images or ():
            path = Path(filename).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(path)
            mime = mimetypes.guess_type(path.name)[0] or "image/png"
            if not mime.startswith("image/"):
                raise ValueError(f"Not an image: {path}")
            encoded = base64.b64encode(path.read_bytes()).decode("ascii")
            parts.append({"type": "image_url", "image_url": {
                "url": f"data:{mime};base64,{encoded}"}})
        result = self._http(url, data={
            "model": model, "temperature": temperature,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": parts if images else prompt}]},
            key=key, timeout=self.timeout)
        try:
            content = result["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as error:
            raise ValueError("Missing chat completion content") from error
        if isinstance(content, list):
            content = "".join(item.get("text", "") for item in content
                              if isinstance(item, dict))
        if not isinstance(content, str):
            raise ValueError("Unexpected response content")
        return self._parse(content)

    def _codex(self, system, prompt, images):
        if shutil.which(self.codex_exe) is None:
            raise RuntimeError("Codex CLI unavailable: install/login first")
        with tempfile.TemporaryDirectory(prefix="ai_runtime_") as directory:
            output = Path(directory) / "result.json"
            argv = [self.codex_exe, "exec", "--sandbox", "read-only",
                    "--skip-git-repo-check", "--output-last-message", str(output)]
            if self.codex_model:
                argv.extend(["--model", self.codex_model])
            for filename in images or ():
                path = Path(filename).expanduser().resolve()
                if not path.is_file():
                    raise FileNotFoundError(path)
                argv.extend(["--image", str(path)])
            argv.append("-")
            task = (f"SYSTEM:\n{system}\n\nUSER:\n{prompt}\n\n"
                    "Return only one JSON object. Do not edit files or use tools.")
            completed = subprocess.run(argv, cwd=directory, input=task,
                                       text=True, capture_output=True,
                                       timeout=self.timeout, check=False)
            if completed.returncode or not output.is_file():
                raise RuntimeError(f"Codex failure ({completed.returncode}): "
                                   f"{(completed.stderr or completed.stdout)[-800:]}")
            return self._parse(output.read_text(encoding="utf-8"))

    def ask(self, system, prompt, *, images=None, temperature=0.1):
        """Return JSON from the selected provider, with automatic fallback."""
        failures = []
        if self.provider == "codex":
            ready = True
            try:
                if self.cooldown_file.is_file():
                    ready = time.time() >= json.loads(
                        self.cooldown_file.read_text())["retry_after"]
            except (OSError, ValueError, KeyError):
                pass
            if ready:
                try:
                    answer = self._codex(system, prompt, images)
                    self.cooldown_file.unlink(missing_ok=True)
                    return answer
                except Exception as error:
                    failures.append(f"codex: {error}")
                    self.state_dir.mkdir(parents=True, exist_ok=True)
                    quota = bool(re.search(
                        r"usage limit|quota|credits exhausted|out of credits",
                        str(error), re.I))
                    delay = 21600 if quota else 240
                    self.cooldown_file.write_text(json.dumps({
                        "retry_after": time.time() + delay, "reason": str(error)[:300]}))
                    LOG.warning("Codex failed, trying remote: %s", error)
        if self.provider in ("codex", "remote"):
            try:
                return self._completion(self.remote_url, self.remote_model,
                                        self.remote_key, system, prompt, images, temperature)
            except Exception as error:
                failures.append(f"remote: {error}")
                LOG.warning("Remote failed, trying local: %s", error)
        try:
            with self.local_session():
                return self._completion(self.local_url, self.local_model,
                                        self.local_key, system, prompt, images, temperature)
        except Exception as error:
            raise RuntimeError("Providers exhausted: " +
                               "; ".join(failures + [f"local: {error}"])) from error

    @staticmethod
    def _command(argv, timeout=60):
        result = subprocess.run(argv, capture_output=True, text=True, check=False,
                                stdin=subprocess.DEVNULL, timeout=timeout)
        if result.returncode:
            raise RuntimeError(f"{argv[:4]} failed: "
                               f"{(result.stderr or result.stdout)[-800:]}")
        return result.stdout

    def _strata_running(self):
        output = self._command([self.strata_exe, "launch", "--status",
                                "--output", "json"], timeout=15)
        info, _ = json.JSONDecoder().raw_decode(output.lstrip())
        if info.get("ok") is not True or not isinstance(info.get("running"), list):
            raise RuntimeError("Invalid Strata status")
        return info["running"]

    def _stop_strata(self):
        """<summary>Unload the configured preset and any script-owned Strata workers.</summary>"""
        running = self._strata_running()
        expected = self.strata_preset.stem.lower().replace("_", "-")
        matches = [r for r in running if isinstance(r, dict)
                   and r.get("state") in ("ready", "starting")
                   and str(r.get("name", "")).lower().replace("_", "-") == expected]
        if any(row not in matches for row in running):
            raise RuntimeError("Other Strata presets active; refusing GPU handoff")
        if matches:
            self._command([self.strata_exe, "launch", "--stop",
                           "--preset", self.strata_preset.stem])
            self._wait(lambda: not self._strata_running(), 45, "Strata unload")
        self._stop_strata_script()
        self._wait_strata_gpu_release()

    @staticmethod
    def _process_stat(pid):
        """<summary>Read a Linux process state, session ID, and start time.</summary>"""
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        return fields[0], int(fields[3]), int(fields[19])

    def _stop_strata_script(self):
        """<summary>Stop only the current user's recorded Strata launch session.</summary>"""
        try:
            session = json.loads(self.strata_session_file.read_text())
        except FileNotFoundError:
            return
        boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        leader = session["pid"]
        if session["boot_id"] != boot_id or leader <= 1 or leader == os.getsid(0):
            self.strata_session_file.unlink()
            return

        def members():
            """<summary>Find live members while rejecting a reused session leader PID.</summary>"""
            try:
                _, sid, start_time = self._process_stat(leader)
                if sid != leader or start_time != session["start_time"]:
                    return []
            except FileNotFoundError:
                # The shell may exit while its workers still hold the session ID.
                pass
            pids = []
            for path in Path("/proc").glob("[0-9]*"):
                try:
                    if path.stat().st_uid != os.getuid():
                        continue
                    pid = int(path.name)
                    state, sid, _ = self._process_stat(pid)
                    if sid == leader and state != "Z":
                        pids.append(pid)
                except (FileNotFoundError, ProcessLookupError, PermissionError):
                    continue
            return pids

        for stop_signal in (signal.SIGTERM, signal.SIGKILL):
            pids = members()
            if not pids:
                break
            for pid in pids:
                try:
                    if os.getsid(pid) == leader:
                        os.kill(pid, stop_signal)
                except ProcessLookupError:
                    continue
            try:
                self._wait(lambda: not members(), 8, "script-owned Strata exit")
                break
            except RuntimeError:
                if stop_signal == signal.SIGKILL:
                    raise
        self.strata_session_file.unlink()

    def _wait_strata_gpu_release(self):
        end = time.monotonic() + 30
        while True:
            try:
                output = self._command(
                    ["nvidia-smi", "--query-compute-apps=process_name",
                     "--format=csv,noheader,nounits"], timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                LOG.warning("Cannot inspect GPU; trusting Strata launch status")
                return
            busy = [line for line in output.splitlines()
                    if "strata" in line.lower() or "llama" in line.lower()]
            if not busy:
                return
            if time.monotonic() >= end:
                raise RuntimeError("Strata still holds GPU resources: " + repr(busy))
            time.sleep(1)

    def _local_network_urls(self):
        """<summary>Build candidate URLs from addresses assigned to this host.</summary>"""
        try:
            interfaces = json.loads(self._command(["ip", "-j", "address", "show", "up"], timeout=3))
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
            return
        endpoint = urlsplit(self._loopback_url)
        for interface in interfaces:
            for info in interface.get("addr_info", []):
                address = ipaddress.ip_address(info["local"])
                if address.is_loopback or (address.version == 6 and address.is_link_local):
                    continue
                host = f"[{address}]" if address.version == 6 else str(address)
                netloc = f"{host}:{endpoint.port}" if endpoint.port is not None else host
                yield endpoint._replace(netloc=netloc).geturl()

    def _local_ready(self):
        """<summary>Prefer loopback, then try this host's network addresses in local mode.</summary>"""
        if self._strata_endpoint_ready(self._loopback_url):
            self.local_url = self._loopback_url
            return True
        if self.provider == "local":
            for url in self._local_network_urls():
                if self._strata_endpoint_ready(url):
                    if self.local_url != url:
                        LOG.warning("Strata unavailable on loopback; using local network endpoint %s", url)
                    self.local_url = url
                    return True
        return False

    def _strata_endpoint_ready(self, endpoint):
        """<summary>Select an available model and check whether the endpoint is ready.</summary>"""
        base = endpoint.removesuffix("/v1/chat/completions").rstrip("/")
        try:
            data = self._http(base + "/v1/models", key=self.local_key, timeout=3)
        except RuntimeError:
            if not self._configured_local_model:
                return False
            try:
                headers = {"Authorization": "Bearer " + self.local_key} if self.local_key else {}
                with urlopen(Request(base + "/health", headers=headers), timeout=3) as response:
                    if response.status == 200:
                        self.local_model = self._configured_local_model
                    return response.status == 200
            except OSError:
                return False
        models = [row["id"] for row in data.get("data", [])
                  if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip()]
        if self._configured_local_model in models:
            self.local_model = self._configured_local_model
            return True
        if self.provider == "local" and models:
            if self.local_model != models[0]:
                LOG.warning("Using model served by local Strata: %s", models[0])
            self.local_model = models[0]
            return True
        return False

    def _start_strata_script(self, script):
        """<summary>Run the startup script and wait for a usable local model.</summary>"""
        if not script.is_absolute() or not script.is_file():
            raise FileNotFoundError(f"Expected an absolute path to a Strata script: {script}")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._stop_strata_script()
        with (self.state_dir / "strata_startup.log").open("a") as output:
            process = subprocess.Popen(
                ["bash", str(script)], cwd=script.parent, stdin=subprocess.DEVNULL,
                stdout=output, stderr=subprocess.STDOUT, start_new_session=True)

        def ready():
            """<summary>Detect script errors and check whether inference is available.</summary>"""
            status = process.poll()
            if status not in (None, 0):
                raise RuntimeError(f"Strata startup script exited with status {status}")
            return self._local_ready()

        try:
            _, _, start_time = self._process_stat(process.pid)
            boot_id = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            with tempfile.NamedTemporaryFile(mode="w", dir=self.state_dir, delete=False) as handle:
                json.dump({"pid": process.pid, "start_time": start_time, "boot_id": boot_id}, handle)
                temporary = Path(handle.name)
            try:
                os.replace(temporary, self.strata_session_file)
            finally:
                temporary.unlink(missing_ok=True)
            self._wait(ready, self.strata_timeout, "Strata model from startup script")
        except BaseException:
            # The model workers may be in a different process group within the session.
            if self.strata_session_file.exists():
                self._stop_strata_script()
            elif process.poll() is None:
                process.kill()
            process.wait()
            raise

    def _start_strata(self):
        """<summary>Start Strata with the optional script or the configured preset.</summary>"""
        if (self.provider == "local" or self.strata_start) and self._local_ready():
            return
        if self.strata_start:
            try:
                self._start_strata_script(self.strata_start)
                return
            except (OSError, RuntimeError) as error:
                LOG.warning("Strata script %s failed; trying preset: %s", self.strata_start, error)

        if not self.strata_preset.is_file():
            raise FileNotFoundError(self.strata_preset)
        port = urlsplit(self._loopback_url).port
        if port is None:
            raise ValueError("local_url needs a port")
        deadline = time.monotonic() + self.strata_timeout
        self._command([self.strata_exe, "launch", "--preset", self.strata_preset.stem,
                       "--port", str(port), "--access", "local",
                       "--no-tui", "--yes"], timeout=self.strata_timeout)
        self._wait(self._local_ready, max(0, deadline - time.monotonic()), "Strata model")

    def _comfy_ready(self):
        try:
            self._http(self.comfy_url + "/system_stats", timeout=3)
            return True
        except RuntimeError:
            return False

    def _assert_comfy_idle(self):
        queue = self._http(self.comfy_url + "/queue", timeout=5)
        if (not isinstance(queue, dict) or
                not isinstance(queue.get("queue_running"), list) or
                not isinstance(queue.get("queue_pending"), list)):
            raise RuntimeError("Cannot verify ComfyUI queue; refusing to stop")
        if queue["queue_running"] or queue["queue_pending"]:
            raise RuntimeError("ComfyUI has unfinished jobs; refusing GPU handoff")

    def _verified_comfy_pid(self):
        """Find only a same-user ComfyUI main.py that owns the target TCP port."""
        if os.name != "posix" or not Path("/proc/net/tcp").is_file():
            return None
        port = urlsplit(self.comfy_url).port
        if port is None:
            return None
        inodes = set()
        for filename in ("/proc/net/tcp", "/proc/net/tcp6"):
            try:
                lines = Path(filename).read_text().splitlines()[1:]
            except OSError:
                continue
            for line in lines:
                fields = line.split()
                if len(fields) > 9 and fields[3] == "0A" and int(
                        fields[1].rsplit(":", 1)[-1], 16) == port:
                    inodes.add(fields[9])
        for proc in Path("/proc").iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if proc.stat().st_uid != os.getuid():
                    continue
                cmd = (proc / "cmdline").read_bytes().replace(
                    b"\x00", b" ").decode("utf-8", "replace").lower()
                cwd = str((proc / "cwd").resolve()).lower()
                if "main.py" not in cmd or ("comfyui" not in cmd and "comfyui" not in cwd):
                    continue
                for fd in (proc / "fd").iterdir():
                    try:
                        link = os.readlink(fd)
                    except OSError:
                        continue
                    if link.startswith("socket:[") and link[8:-1] in inodes:
                        return int(proc.name)
            except (OSError, ValueError):
                continue
        return None

    def _stop_comfy(self):
        if not self._comfy_ready():
            return
        self._assert_comfy_idle()
        process = self.comfy_process
        if process is not None and process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                self._wait(lambda: not self._comfy_ready(), 8, "ComfyUI exit")
                self.comfy_process = None
                return
            except RuntimeError:
                pass
        if self._comfy_ready():
            pid = self._verified_comfy_pid()
            if pid is not None:
                os.kill(pid, signal.SIGTERM)
            elif self.comfy_stop and self.comfy_stop.is_absolute() and self.comfy_stop.is_file():
                self._command(["bash", str(self.comfy_stop)])
            else:
                raise RuntimeError("Cannot verify ComfyUI process; refusing broad kill")
        self._wait(lambda: not self._comfy_ready(), 30, "ComfyUI exit")
        self.comfy_process = None

    def _start_comfy(self):
        if self._comfy_ready():
            return
        script = self.comfy_start
        if script is None or not script.is_absolute() or not script.is_file():
            raise RuntimeError("ComfyUI offline; configure absolute comfy_start script")
        self.state_dir.mkdir(parents=True, exist_ok=True)
        with (self.state_dir / "comfy_startup.log").open("a") as output:
            self.comfy_process = subprocess.Popen(
                ["bash", str(script)], cwd=str(script.parent),
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                start_new_session=True)
        self._wait(self._comfy_ready, self.startup_timeout, "ComfyUI start")

    @staticmethod
    def _wait(check, timeout, label):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(1)
        raise RuntimeError(f"Timed out waiting for {label}")

    @contextmanager
    def _lease(self, mode):
        """Hold a cross-thread and cross-process GPU lock for the whole operation."""
        with _GPU_MUTEX:
            if self._depth:
                if mode != self._mode:
                    raise RuntimeError("Cannot change GPU mode inside an active session")
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                return
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with self.lock_path.open("a+b") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
                self._depth, self._mode = 1, mode
                try:
                    if mode == "local":
                        self._stop_comfy()
                        self._start_strata()
                    else:
                        self._stop_strata()
                        self._start_comfy()
                    yield
                finally:
                    self._depth, self._mode = 0, None
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    @contextmanager
    def local_session(self):
        """Ensure Strata is loaded; hold the GPU throughout local inference."""
        with self._lease("local"):
            yield self

    @contextmanager
    def comfy_session(self):
        """Ensure ComfyUI is loaded; hold the GPU for the entire queued job."""
        with self._lease("comfy"):
            yield self

    def run_comfy(self, workflow, *, timeout=3600, poll_seconds=2):
        """Submit an API-format graph and wait for its history result.

        Image uploads/downloads and workflow edits remain the caller's job.
        """
        if not isinstance(workflow, dict) or not workflow:
            raise ValueError("workflow must be a nonempty ComfyUI API graph")
        with self.comfy_session():
            accepted = self._http(self.comfy_url + "/prompt", data={
                "prompt": workflow, "client_id": uuid4().hex}, timeout=30)
            prompt_id = accepted.get("prompt_id")
            if not prompt_id:
                raise RuntimeError(f"ComfyUI declined workflow: {accepted}")
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                history = self._http(self.comfy_url + "/history/" + prompt_id, timeout=15)
                if prompt_id in history:
                    result = history[prompt_id]
                    status = result.get("status", {})
                    if status.get("status_str") == "error" or status.get("completed") is False:
                        raise RuntimeError(f"ComfyUI render failed: {status}")
                    return result
                time.sleep(poll_seconds)
            raise TimeoutError(f"ComfyUI job {prompt_id} still active; "
                               "queue guard prevents stopping it until completion")
