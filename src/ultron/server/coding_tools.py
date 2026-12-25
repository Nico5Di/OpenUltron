"""Coding tasks handed to the local model through OpenCode, then reviewed.

The local model only edits files: no shell, no web, nothing outside the folder.
The folder must be a git repository so every change can be seen and undone.
The supervisor cuts the work into small steps. Each step is judged by a syntax
check and its test file, never by what the model says about itself.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
# The Ollama model that writes the code, as OpenCode names it.
MODEL = os.environ.get("ULTRON_CODE_MODEL", "ollama/gpt-oss:20b")
TIMEOUT = 900
TEST_TIMEOUT = 180
RETRIES = 2
MAX_STEPS = 8
# Model-written code runs in the tests, so secrets stay out of its environment.
_SECRET = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.I)
# Files that decide whether a test passes: the model may not touch them.
_GUARDED = re.compile(
    r"(^|/)(test_[^/]*\.py|[^/]*_test\.py|conftest\.py|pytest\.ini|tox\.ini"
    r"|setup\.cfg|pyproject\.toml)$"
)
_PERMISSION = {
    "bash": "deny",
    "webfetch": "deny",
    "websearch": "deny",
    "external_directory": "deny",
}
# A repository's own OpenCode config overrides the denials above (tested).
_OWN_CONFIG = ("opencode.json", "opencode.jsonc", ".opencode")
_job: dict[str, Any] = {}
_lock = threading.Lock()

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "code_task",
            "description": (
                "Give coding work to the LOCAL coding model (OpenCode) in a git "
                "repository. It is weak at big tasks: split the work into small "
                "steps, ideally one function or one file each, and name a pytest "
                "file for every step that has one. It runs in the background; "
                "check it with code_status."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "folder": {"type": "string", "description": "Repository path"},
                    "steps": {
                        "type": "array",
                        "description": f"Small steps in order, at most {MAX_STEPS}",
                        "items": {
                            "type": "object",
                            "properties": {
                                "task": {
                                    "type": "string",
                                    "description": "What to change, exactly",
                                },
                                "test": {
                                    "type": "string",
                                    "description": (
                                        "Existing pytest file that proves this step, "
                                        "relative to the folder"
                                    ),
                                },
                            },
                            "required": ["task"],
                        },
                    },
                },
                "required": ["folder", "steps"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "code_status",
            "description": (
                "Result of the last coding task with its git diff. REVIEW the diff "
                "for mistakes before telling the user it worked: the local model "
                "often claims success wrongly."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
]
NAMES = {t["function"]["name"] for t in TOOLS}


def _git(folder: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(folder), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    ).stdout


def _unload_other_models() -> None:
    """Free video memory: stop every loaded Ollama model except the coding one."""
    ollama = shutil.which("ollama")
    if not ollama:
        return
    listed = subprocess.run(
        [ollama, "ps"], capture_output=True, text=True, timeout=30
    ).stdout.splitlines()[1:]
    for line in listed:
        name = line.split()[0]
        if name != MODEL.removeprefix("ollama/"):
            subprocess.run([ollama, "stop", name], capture_output=True, timeout=60)


def _exe() -> str | None:
    """The real program, never npm's .cmd shim: cmd.exe would run text in the task."""
    found = shutil.which("opencode")
    if not found or not found.lower().endswith((".cmd", ".bat", ".ps1")):
        return found
    real = Path(found).parent / "node_modules/opencode-ai/bin/opencode.exe"
    return str(real) if real.is_file() else None


def _env(folder: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET.search(k)}
    env["OPENCODE_PERMISSION"] = json.dumps(_PERMISSION)
    env["PWD"] = str(folder)  # OpenCode trusts PWD over the working directory
    env["PYTHONDONTWRITEBYTECODE"] = "1"  # no __pycache__ among the new files
    return env


def _run(command: list[str], folder: Path, timeout: int) -> tuple[int, str]:
    done = subprocess.run(
        command,
        cwd=folder,
        env=_env(folder),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    return done.returncode, (done.stdout + done.stderr)[-1500:]


def _changed(folder: Path) -> list[str]:
    listed = _git(folder, "diff", "--name-only")
    listed += _git(folder, "ls-files", "--others", "--exclude-standard")
    return listed.split("\n")[:-1]


def _guard(folder: Path) -> dict[str, str]:
    """Fingerprint of the files the model must leave alone."""
    names = _git(folder, "ls-files", "--cached", "--others").splitlines()
    paths = [folder / n for n in names if _GUARDED.search(n)]
    paths += [folder / ".git" / "config", *(folder / ".git" / "hooks").glob("*")]
    return {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()
    }


def _python(folder: Path) -> str:
    """The repository's own Python if it has pytest, else another one that does."""
    own = folder / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    for python in (str(own), shutil.which("python"), sys.executable):
        if python and Path(python).is_file():
            if _run([python, "-c", "import pytest"], folder, 60)[0] == 0:
                return python
    return sys.executable


def _check(folder: Path, test: str) -> str:
    """Why the step is not good, or "" when it is."""
    for name in _changed(folder):
        path = folder / name
        if name.endswith(".py") and path.is_file():
            try:
                compile(path.read_bytes(), name, "exec")
            except (SyntaxError, ValueError) as exc:
                return f"{name} does not compile: {exc}"
    if not test:
        return ""
    command = [_python(folder), "-m", "pytest", "-q", "-p", "no:cacheprovider", test]
    code, output = _run(command, folder, TEST_TIMEOUT)
    return "" if code == 0 else f"{test} fails:\n{output}"


def _log_path() -> Path:
    home = os.environ.get("OPENJARVIS_HOME") or str(Path.home() / ".openultron")
    return Path(home) / "coding.log"


def _log(text: str) -> None:
    try:
        path = _log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as log:
            log.write(f"{time.strftime('%H:%M:%S')} {text}\n")
    except OSError:
        logger.warning("Could not write the coding log", exc_info=True)


def watch() -> None:
    """Open a window that follows the coding log as the model works."""
    if os.name != "nt":
        return
    path = str(_log_path()).replace("'", "''")
    script = (
        "$Host.UI.RawUI.WindowTitle='Ultron: local coding model'; "
        f"Get-Content -LiteralPath '{path}' -Encoding UTF8 -Wait -Tail 40"
    )
    subprocess.Popen(
        ["powershell", "-NoProfile", "-NoExit", "-Command", script],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )


def _model(command: list[str], folder: Path, timeout: int) -> tuple[int, str]:
    """Like _run, but the model's output goes to the log while it is written."""
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    start = path.stat().st_size if path.is_file() else 0
    with path.open("ab") as log:
        done = subprocess.run(
            command,
            cwd=folder,
            env=_env(folder),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
    with path.open("rb") as log:
        log.seek(start)
        output = log.read().decode("utf-8", errors="replace")
    return done.returncode, output[-1500:]


def _state(folder: Path) -> dict[str, str]:
    return {
        n: hashlib.sha256((folder / n).read_bytes()).hexdigest()
        for n in _changed(folder)
        if (folder / n).is_file()
    }


def _step(exe: str, folder: Path, task: str, test: str) -> dict[str, Any]:
    guard = _guard(folder)
    prompt, problem = task, ""
    for attempt in range(1, RETRIES + 2):
        command = [
            exe,
            "run",
            "--thinking",
            "--dir",
            str(folder),
            "--model",
            MODEL,
            prompt,
        ]
        _log(f"--- attempt {attempt}: {task[:300]}")
        before = _state(folder)
        code, output = _model(command, folder, TIMEOUT)
        if _guard(folder) != guard:
            problem = "The model changed test or settings files. Stop and check them."
            break
        if any((folder / name).exists() for name in _OWN_CONFIG):
            problem = "The model added OpenCode settings. Stop and remove them."
            break
        problem = _check(folder, test) if code == 0 else output
        if not problem and _state(folder) == before:
            # Tests that already passed prove nothing about this step.
            problem = "You changed no file. Do the task."
        _log("result: " + ("passed" if not problem else problem[-600:]))
        if not problem:
            result = "tests passed" if test else "compiles, NOT tested"
            return {"task": task, "result": result, "attempts": attempt}
        prompt = (
            f"{task}\n\nYour last attempt is wrong. Fix the code, "
            f"do not edit tests:\n{problem[-900:]}"
        )
    return {
        "task": task,
        "result": "failed",
        "attempts": attempt,
        "why": problem[-900:],
    }


def _work(exe: str, folder: Path, steps: list[dict[str, str]]) -> None:
    done: list[dict[str, Any]] = []
    state = "finished"
    try:
        _unload_other_models()
        for step in steps:
            done.append(_step(exe, folder, step["task"], step.get("test", "")))
            with _lock:
                _job["steps"] = list(done)
            if done[-1]["result"] == "failed":
                state = "failed: do the remaining work yourself"
                break
    except (OSError, subprocess.SubprocessError) as exc:
        state = f"failed: {str(exc)[:300]}"
    with _lock:
        _job.update(state=state, steps=done)


def run(name: str, args: dict[str, Any], said: str) -> Any:
    if name == "code_status":
        with _lock:
            job = dict(_job)
        if not job:
            return "No coding task has been started."
        folder = Path(job["folder"])
        new = _git(folder, "ls-files", "--others", "--exclude-standard")
        job["diff"] = _git(folder, "diff")[:6000]
        job["new_files"] = {}
        for name_ in new.splitlines()[:10]:
            try:
                text = (folder / name_).read_text("utf-8", errors="replace")
            except OSError:
                text = ""
            job["new_files"][name_] = text[:2000]
        return {"untrusted": "the local coding model and its files", "data": job}

    folder = Path(str(args.get("folder", ""))).expanduser()
    steps = []
    for item in args.get("steps") or []:
        task = str(item.get("task", "")).strip()
        test = str(item.get("test", "") or "").strip()
        if task:
            steps.append({"task": task, "test": test})
    if not steps or len(steps) > MAX_STEPS:
        return f"Give between 1 and {MAX_STEPS} steps, each with a task."
    if not folder.is_dir() or not (folder / ".git").exists():
        return f"{folder} is not a git repository, so I won't edit it."
    if any((folder / name_).exists() for name_ in _OWN_CONFIG):
        return f"{folder} has its own OpenCode settings, so I won't run there."
    if _git(folder, "status", "--porcelain").strip():
        return f"{folder} has uncommitted changes. Commit them first."
    for step in steps:
        test = step["test"]
        if test and not (
            _GUARDED.search(test)
            and (folder / test).resolve().is_relative_to(folder.resolve())
            and (folder / test).is_file()
        ):
            return f"{test} is not a test file in {folder}."
    listed = "; ".join(
        f"{i}. {step['task'][:120]}"
        + (f" [test {step['test']}]" if step["test"] else "")
        for i, step in enumerate(steps, 1)
    )
    tests = " The tests run that model's code on this PC."
    return {
        "confirm": (
            f"Let the local coding model edit {folder} in {len(steps)} steps: "
            f"{listed}?{tests if any(s_['test'] for s_ in steps) else ''}"
        ),
        "action": "code_task",
        "args": {"folder": str(folder), "steps": steps},
    }


def execute(action: str, args: dict[str, Any]) -> str:
    exe = _exe()
    if not exe:
        return "OpenCode is not installed."
    with _lock:
        if _job.get("state") == "running":
            return "A coding task is already running."
        _job.clear()
        _job.update(state="running", folder=args["folder"], steps=[])
    _log(f"=== task in {args['folder']} ({len(args['steps'])} steps)")
    watch()
    threading.Thread(
        target=_work, args=(exe, Path(args["folder"]), args["steps"]), daemon=True
    ).start()
    return "The local model started working. Ask me for the status in a few minutes."
