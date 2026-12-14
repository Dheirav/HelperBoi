"""
Make sure an Ollama server is there for the CLI, and stop only one that the CLI started.

Why this exists: the CLI used to start `ollama serve` and then `ollama run mistral` on every launch. The second
downloads mistral if it is missing, loads a model the agent does not use, and was started with the terminal as
its input. None of that is needed, because the chat request loads whatever model it names.
"""

import subprocess
import time

import requests

from modules.platform_compat import ollama_endpoint


class OllamaServerManager:
    def __init__(self, endpoint=None, timeout=60.0, clock=time.monotonic, sleep=time.sleep):
        self.endpoint = (endpoint or ollama_endpoint()).rstrip("/")
        self.timeout, self.clock, self.sleep = timeout, clock, sleep
        self.serve_proc = None                   # set only for a server this object started

    def reachable(self):
        try:
            return requests.get(f"{self.endpoint}/api/tags", timeout=2).status_code == 200
        except Exception:
            return False

    def start(self):
        """True when a server answers. False is not fatal: `read`, `write` and `undo` need no model."""
        if self.reachable():
            return True
        try:
            self.serve_proc = subprocess.Popen(["ollama", "serve"], stdin=subprocess.DEVNULL,
                                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False                         # not installed, or not on PATH
        started = self.clock()
        while self.clock() - started < self.timeout:
            if self.reachable():
                return True
            if self.serve_proc.poll() is not None:
                break                            # it ended, so waiting longer cannot help
            self.sleep(1)
        self.stop()
        return False

    def stop(self):
        if self.serve_proc is None:
            return
        self.serve_proc.terminate()
        self.serve_proc.wait()
        self.serve_proc = None
