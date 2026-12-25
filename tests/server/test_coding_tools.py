import subprocess
from pathlib import Path

from ultron.server import coding_tools


def _repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _commit(folder: Path) -> None:
    git = ["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "t"], check=True)


def _ask(folder: Path, test: str = ""):
    args = {"folder": str(folder), "steps": [{"task": "x", "test": test}]}
    return coding_tools.run("code_task", args, "")


def _model(monkeypatch, *writes):
    """A fake OpenCode that writes one file per call; tests run for real."""
    queue = list(writes)
    monkeypatch.setattr(coding_tools, "_log", lambda text: None)

    def run(command, folder, timeout):
        name, text = queue.pop(0)
        (folder / name).write_text(text, "utf-8")
        return 0, "I fixed it"

    monkeypatch.setattr(coding_tools, "_model", run)


def _tested_repo(path: Path) -> Path:
    folder = _repo(path)
    (folder / "test_a.py").write_text(
        "from a import f\n\ndef test_f():\n    assert f() == 1\n", "utf-8"
    )
    _commit(folder)
    return folder


def test_non_repository_is_refused(tmp_path):
    assert "not a git repository" in _ask(tmp_path)


def test_coding_task_needs_confirmation(tmp_path):
    result = _ask(_repo(tmp_path))
    assert result["action"] == "code_task" and "confirm" in result


def test_local_model_gets_no_shell_web_or_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "s")
    assert set(coding_tools._PERMISSION.values()) == {"deny"}
    assert "SOME_API_KEY" not in coding_tools._env(tmp_path)


def test_uncommitted_work_is_not_mixed_with_the_models(tmp_path):
    (_repo(tmp_path) / "mine.py").write_text("x = 1", "utf-8")
    assert "uncommitted" in _ask(tmp_path)


def test_repository_cannot_lift_the_denials(tmp_path):
    (_repo(tmp_path) / "opencode.json").write_text("{}", "utf-8")
    assert "OpenCode settings" in _ask(tmp_path)


def test_test_file_must_be_inside_the_folder(tmp_path):
    assert "not a test file" in _ask(_repo(tmp_path), "../test_x.py")


def test_wrong_code_is_retried_until_the_test_passes(tmp_path, monkeypatch):
    folder = _tested_repo(tmp_path)
    _model(
        monkeypatch,
        ("a.py", "def f(:\n"),
        ("a.py", "def f():\n    return 2\n"),
        ("a.py", "def f():\n    return 1\n"),
    )
    result = coding_tools._step("opencode", folder, "write f", "test_a.py")
    assert result["result"] == "tests passed" and result["attempts"] == 3


def test_editing_the_test_does_not_count_as_passing(tmp_path, monkeypatch):
    folder = _tested_repo(tmp_path)
    _model(monkeypatch, ("test_a.py", "def test_f():\n    pass\n"))
    result = coding_tools._step("opencode", folder, "write f", "test_a.py")
    assert result["result"] == "failed" and "changed test" in result["why"]


def test_a_step_that_changes_nothing_is_not_passed(tmp_path, monkeypatch):
    folder = _repo(tmp_path)
    (folder / "test_a.py").write_text("def test_ok():\n    pass\n", "utf-8")
    _commit(folder)
    monkeypatch.setattr(coding_tools, "_log", lambda text: None)
    monkeypatch.setattr(coding_tools, "_model", lambda *a: (0, "done"))
    result = coding_tools._step("opencode", folder, "clean up", "test_a.py")
    assert result["result"] == "failed" and "no file" in result["why"]
