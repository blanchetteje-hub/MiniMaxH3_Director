"""Run-scoped logging for the sequential pipeline."""
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
import traceback


class ConsoleTee:
    """Mirror Python console output while retaining the original stream."""
    _run_console_tee = True

    def __init__(self, stream, log, lock):
        self.stream = stream
        self.log = log
        self.lock = lock

    def write(self, value):
        with self.lock:
            self.log.write(value)
            self.log.flush()
            return self.stream.write(value)

    def flush(self):
        with self.lock:
            self.log.flush()
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def run_logs(root, engine):
    """Append to this run's logs, including failures; restore runtime on exit."""
    directory = Path(root) / "logs"
    directory.mkdir(parents=True, exist_ok=True)
    console = directory / "console_logs.txt"
    history = directory / "prompt_history.txt"
    previous = engine.CONSOLE_LOG_FILE, engine.PROMPT_HISTORY_FILE
    lock = threading.RLock()
    with console.open("a", encoding="utf-8") as log:
        engine.CONSOLE_LOG_FILE = str(console)
        engine.PROMPT_HISTORY_FILE = str(history)
        try:
            with redirect_stdout(ConsoleTee(sys.stdout, log, lock)), \
                 redirect_stderr(ConsoleTee(sys.stderr, log, lock)):
                print(f"--- Run invocation {datetime.now(timezone.utc).isoformat()} ---", flush=True)
                try:
                    yield
                except BaseException:
                    traceback.print_exc()
                    raise
        finally:
            engine.CONSOLE_LOG_FILE, engine.PROMPT_HISTORY_FILE = previous
