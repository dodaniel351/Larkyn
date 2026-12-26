"""Where sign-ins and keys are kept, and how helper programs are started and ended."""

import subprocess
import sys
import threading
import time

from larkyn import programs, win
from larkyn.accounts import Accounts
from larkyn.config import app_data_dir

SECRET = "sk-very-secret-key"
PYTHON = sys._base_executable  # a venv's python.exe only starts this one


def test_sign_ins_survive_a_restart_and_cant_be_read_in_the_file():
    accounts = Accounts()
    accounts.set("claude", {"key": SECRET})
    accounts.set("chatgpt", {"email": "someone@example.com"})
    again = Accounts()
    assert again.get("claude") == {"key": SECRET}
    assert again.get("chatgpt") == {"email": "someone@example.com"}
    raw = b"".join(path.read_bytes() for path in app_data_dir().iterdir() if path.is_file())
    assert raw and SECRET.encode() not in raw and b"example.com" not in raw

    again.set("claude", {})
    assert Accounts().get("claude") == {} and Accounts().get("chatgpt")


def test_nobody_can_change_what_is_known_by_accident():
    accounts = Accounts()
    accounts.set("claude", {"key": SECRET})
    accounts.get("claude")["key"] = "other"
    assert accounts.get("claude") == {"key": SECRET}


def test_a_damaged_file_counts_as_empty_and_can_be_replaced():
    for junk in (b"", b"not encrypted", win.protect(b"not json")):
        (app_data_dir() / "accounts.dat").write_bytes(junk)
        accounts = Accounts()
        assert accounts.get("claude") == {}
        accounts.set("claude", {"key": SECRET})
        assert Accounts().get("claude") == {"key": SECRET}


def test_a_program_that_leaves_another_one_running_is_not_waited_for():
    # The Ollama app stays, and would keep a pipe to it open.
    leave = ("import subprocess, sys; print('started', flush=True); "
             "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'])")
    start = time.monotonic()
    assert programs.run_hidden([PYTHON, "-c", leave], timeout=30).strip() == "started"
    assert time.monotonic() - start < 4


def _start_family():
    """A program that has started another one: (process, tether, the child's ID)."""
    parent = programs.start(
        [PYTHON, "-c", "import subprocess, sys, time; "
         "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
         "print(child.pid, flush=True); time.sleep(60)"], stdout=subprocess.PIPE)
    tether = win.Tether(parent)
    return parent, tether, int(parent.stdout.readline())


def _runs(pid: int) -> bool:
    tasks = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True)
    return str(pid).encode() in tasks.stdout


def test_ending_a_program_also_ends_what_it_started(wait_for):
    parent, tether, child = _start_family()
    assert _runs(child)
    tether.end()
    tether.end()  # once more does no harm
    assert parent.wait(5) is not None
    wait_for(lambda: not _runs(child))


def test_two_threads_ending_a_program_close_its_handle_once(monkeypatch):
    close, closed = win._kernel32.CloseHandle, []
    monkeypatch.setattr(win._kernel32, "CloseHandle", lambda job: (closed.append(job), close(job)))
    for _ in range(6):  # it takes some luck to have both at the same moment
        program = programs.start([PYTHON, "-S", "-c", "import time; time.sleep(60)"])
        tether, both = win.Tether(program), threading.Barrier(2)
        threads = [threading.Thread(target=lambda: (both.wait(5), tether.end())) for _ in "ab"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        assert program.wait(5) is not None and len(closed) == 1
        closed.clear()


def test_programs_end_with_larkyn_even_if_it_crashes(wait_for):
    parent, tether, child = _start_family()
    win._kernel32.CloseHandle(tether._job)  # what Windows does when a process is gone
    tether._job = None
    assert parent.wait(5) is not None
    wait_for(lambda: not _runs(child))
