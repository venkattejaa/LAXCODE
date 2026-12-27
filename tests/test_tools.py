"""The tools themselves. Destructive commands are only checked, never run."""

import asyncio
import os
import sys

import pytest

from laxcode.tools import get_registry, shell_tools
from laxcode.tools.base import ToolResult, looks_secret
from laxcode.tools.diff_tool import python
from laxcode.tools.shell_tools import WINDOWS


async def use(name, **args) -> ToolResult:
    return await get_registry().get(name).execute(**args)


@pytest.fixture
def no_programs(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("ran a program")

    monkeypatch.setattr(shell_tools, "run_process", never)
    monkeypatch.setattr("laxcode.tools.diff_tool.run_process", never)


def test_the_expected_tools_exist():
    assert set(get_registry().list_tools()) == {
        "read", "edit", "glob", "grep", "bash", "view", "apply_diff", "run_tests", "lint",
    }  # fmt: skip


def test_a_result_that_worked_has_no_error():
    assert ToolResult.ok("x").error == ""
    assert ToolResult.fail("why") == ToolResult(False, error="why")


# The workspace


@pytest.mark.parametrize("place", ["../proj-other/secret.txt", "../proj-other", "/", ".."])
@pytest.mark.parametrize(
    "tool, parameter, args",
    [
        ("read", "file_path", {}),
        ("edit", "file_path", {"old_string": "outside", "new_string": "x"}),
        ("edit", "file_path", {"old_string": "", "new_string": "x"}),
        ("apply_diff", "file_path", {"diff": "@@ -1 +1 @@\n-outside\n+x"}),
        ("lint", "file_path", {}),
        ("glob", "path", {"pattern": "*"}),
        ("grep", "path", {"pattern": "outside"}),
        ("view", "path", {}),
        ("run_tests", "test_path", {}),
        ("bash", "workdir", {"command": "echo hi"}),
    ],
)
async def test_no_tool_leaves_the_workspace(work, no_programs, tool, parameter, args, place):
    result = await use(tool, **{parameter: place}, **args)
    assert not result.success and "outside the workspace" in result.error
    assert (work.parent / "proj-other" / "secret.txt").read_text() == "outside"


async def test_glob_patterns_cannot_climb_out(work):
    result = await use("glob", pattern="../*/*")
    assert "secret" not in result.output


# Reading


async def test_read_numbers_lines_and_says_when_there_is_more(work):
    (work / "a.txt").write_text("\n".join(f"line{i}" for i in range(1, 21)))
    result = await use("read", file_path="a.txt", offset=10, limit=2)
    assert result.output == "10: line10\n11: line11\n(lines 10 to 11 of 20)"
    assert not (await use("read", file_path="missing.txt")).success


async def test_files_that_are_not_text_are_left_alone(work):
    data = b"caf\xe9 \xff"
    (work / "old.txt").write_bytes(data)
    assert "not a UTF-8" in (await use("read", file_path="old.txt")).error
    changed = await use("edit", file_path="old.txt", old_string="caf", new_string="tea")
    assert not changed.success and (work / "old.txt").read_bytes() == data


@pytest.mark.parametrize("name", [".env", ".env.local", "id_rsa", "server.pem", "credentials.json"])
def test_files_with_keys_need_a_yes(name):
    assert looks_secret(f"deep/{name}")
    assert get_registry().get("read").needs_approval({"file_path": f"deep/{name}"})


@pytest.mark.parametrize("name", ["main.py", ".env.example", "environment.py", "keyboard.py"])
def test_ordinary_files_do_not(name):
    assert not get_registry().get("read").needs_approval({"file_path": name})


async def test_another_name_for_a_file_with_keys_does_not_skip_the_question(work):
    (work / ".env").write_text("PASSWORD=hunter2\n")
    names = [".laxcode/nvidia_key.txt"]
    try:
        (work / "notes.txt").symlink_to(work / ".env")
        names.append("notes.txt")
    except OSError:  # Windows allows links only to some users
        assert WINDOWS
    if WINDOWS:
        names += [".env.", ".env ", ".ENV"]
        assert not (await use("read", file_path=".env::$DATA")).success
        assert not (await use("read", file_path="new.txt:hidden")).success
    for name in names:
        assert get_registry().get("read").needs_approval({"file_path": name}), name
    assert get_registry().get("lint").needs_approval({"file_path": ".env"})
    assert "hunter2" not in (await use("grep", pattern="PASSWORD")).output


# Editing


async def test_edit_creates_but_never_overwrites(work):
    assert (await use("edit", file_path="new/a.py", old_string="", new_string="x = 1\n")).success
    assert (work / "new" / "a.py").read_bytes() == b"x = 1\n"
    again = await use("edit", file_path="new/a.py", old_string="", new_string="gone")
    assert "already exists" in again.error
    assert (work / "new" / "a.py").read_bytes() == b"x = 1\n"


async def test_edit_needs_exactly_one_match(work):
    (work / "a.txt").write_text("hello hello")
    for old in ("hello", "bye"):
        assert not (await use("edit", file_path="a.txt", old_string=old, new_string="x")).success
    assert (work / "a.txt").read_text() == "hello hello"


async def test_edit_keeps_windows_line_endings(work):
    (work / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    result = await use("edit", file_path="a.txt", old_string="one\ntwo", new_string="1\n2\n2b")
    assert result.success
    assert (work / "a.txt").read_bytes() == b"1\r\n2\r\n2b\r\nthree\r\n"


# Searching


async def test_grep_finds_text_but_skips_keys_and_other_peoples_code(work):
    for name in ("a.py", "b.toml", ".env", "node_modules/c.py"):
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text("first\nTOKEN = [bold]1\n")
    result = await use("grep", pattern="token")
    assert result.output.splitlines() == ["a.py:2: TOKEN = [bold]1", "b.toml:2: TOKEN = [bold]1"]
    assert (await use("grep", pattern="token", include="*.py")).data["matches_found"] == 1
    assert "Invalid pattern" in (await use("grep", pattern="(")).error


async def test_glob_works_in_a_project_kept_in_a_folder_called_venv(work, monkeypatch):
    (work / "venv" / "app").mkdir(parents=True)
    (work / "venv" / "app" / "a.py").write_text("x")
    assert (await use("glob", pattern="**/*.py")).output == "Nothing matches"
    monkeypatch.chdir(work / "venv" / "app")
    assert (await use("glob", pattern="*.py")).output == "a.py"


async def test_glob_and_view(work):
    (work / "src").mkdir()
    (work / "src" / "a.py").write_text("x")
    assert (await use("glob", pattern="**/*.py")).output == "src/a.py"
    assert "a.py  1 bytes" in (await use("view")).output
    assert not (await use("glob", pattern="/etc/*")).success


# Commands


async def test_commands_run_and_report_failure(work):
    assert "hello" in (await use("bash", command="echo hello")).output
    result = await use("bash", command="exit 3")
    assert not result.success and "Exit code 3" in result.error


async def test_a_slow_command_is_stopped_with_everything_it_started(work):
    child = "import time; time.sleep(3); open('late.txt', 'w').close()"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    (work / "slow.py").write_text(parent)
    code, _ = await shell_tools.run_process([sys.executable, "slow.py"], work, 1)
    assert code is None
    await asyncio.sleep(3)
    assert not (work / "late.txt").exists()


async def test_a_stopped_command_shows_what_it_printed(work):
    (work / "test_it.py").write_text(
        "import time\ndef test_quick(): pass\ndef test_hangs(): time.sleep(60)\n"
    )
    command = [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", "test_it.py"]
    code, text = await shell_tools.run_process(command, work, 6)
    assert code is None and text.startswith("Stopped after 6 seconds.")
    assert "test_quick PASSED" in text and "test_hangs" in text


async def test_endless_output_does_not_fill_the_memory(work):
    code = "print('first'); [print('x' * 9999) for _ in range(900)]; print('last')"
    result = await use("bash", command=f'"{sys.executable}" -c "{code}"')
    text = result.output
    assert text.startswith("first\nxxx") and text.endswith("xxx\nlast\n") and len(text) < 20_000
    assert "bytes left out" in text

    output = shell_tools.Output()
    for _ in range(1000):
        output.add(b"y" * 65536)
    assert len(output.start) + len(output.end) == 2 * output.KEEP
    assert output.lost == 65_536_000 - 2 * output.KEEP


def test_letters_that_arrive_in_two_parts_stay_whole():
    output, text = shell_tools.Output(), "లక్ష్మణ"
    for byte in text.encode() * 100:
        output.add(bytes([byte]))
    assert str(output) == text * 100


@pytest.mark.skipif(not WINDOWS, reason="only Windows has this placeholder")
@pytest.mark.parametrize("real_one_later", [False, True])
async def test_commands_find_python_behind_the_store_placeholder(work, monkeypatch, real_one_later):
    store = work.parent / "WindowsApps"
    store.mkdir()
    (store / "python.exe").write_text("opens the Microsoft Store")
    folders = [str(store), os.path.join(os.environ["SYSTEMROOT"], "System32")]
    if real_one_later:
        folders.append(os.path.dirname(sys.executable))
    monkeypatch.setenv("PATH", os.pathsep.join(folders))
    result = await use("bash", command='python -c "print(6 * 7)"')
    assert result.success and result.output.strip() == "42", result.error


async def test_what_a_finished_command_left_running(work):
    if WINDOWS:  # it can't be found any more, so the user hears about it
        code, text = await shell_tools.run_process("start /b ping -n 4 127.0.0.1", work, 1)
        assert code is None and "may still be" in text
        return
    code, text = await shell_tools.run_process("(sleep 2; touch late.txt) &", work, 1)
    assert code is None and "Stopped" in text
    await asyncio.sleep(2)
    assert not (work / "late.txt").exists()


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /", "rm -rf /*", "rm -fr ~", "rm -r -f .", "sudo rm -rf --no-preserve-root /",
        "cd x && rm -rf ~/", "rm -rf $HOME", 'rm -rf "/"', "rd /s /q C:\\", "del /f /s /q C:\\*",
        "mkfs.ext4 /dev/sda1", "format c:", "dd if=/dev/zero of=/dev/sda", "echo x > /dev/sda",
        "shutdown -h now", "sleep 1; reboot", "init 0", "reg delete HKLM\\X", ":(){ :|:& };:",
        "echo a\nrm -rf /", "rm -rf build .", "rm -rf build /; ls",
    ],
)  # fmt: skip
async def test_destructive_commands_are_refused_without_running(work, no_programs, command):
    result = await use("bash", command=command)
    assert not result.success and "Security error" in result.error


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build", "rm -rf ./dist", "rm -rf /tmp/work", "rm notes.txt", "npm run format src",
        "ruff format .", "git log --format medium", "python halt.py", "grep -r shutdown .",
        "rm -rf dist && pytest .", "rm -rf build && cd ..", "rm -rf dist; ruff check .",
        "rm -rf build\ncd ..", "rm -rf a | tee /", "rd /s /q build", "dd if=a.img of=b.img", "ls > /dev/null", "echo asphalt",
    ],
)  # fmt: skip
def test_normal_commands_are_not_refused(command):
    assert shell_tools.blocked(command) is None


async def test_run_tests_reports_the_result(work):
    (work / "test_it.py").write_text("def test_a(): pass\ndef test_b(): assert 0\n")
    result = await use("run_tests", test_path="test_it.py")
    assert result.data["exit_code"] == 1 and "1 failed, 1 passed" in result.output


async def test_lint_reports_problems_and_never_runs_the_projects_code(work, monkeypatch):
    (work / "a.py").write_text("import os\n")
    (work / "ruff.py").write_text("open('ran.txt', 'w').close()\n")
    result = await use("lint", file_path="a.py")
    assert result.data["issues_found"] and "F401" in result.output
    assert not (work / "ran.txt").exists()


def test_questions_show_short_paths_but_never_hide_where_a_path_leads(work):
    def shown(name, **args):
        return get_registry().get(name).preview(args)

    assert shown("run_tests", test_path=str(work / "tests")) == "pytest tests"
    assert shown("lint", file_path="src/../a.py", fix=True) == "ruff check --fix a.py"
    assert "proj-other" in shown("read", file_path="../proj-other/.env")
    assert shown("bash", command="ls", workdir=str(work)) == "ls"
    assert shown("bash", command="ls", workdir="src") == "ls\nin the folder src"


def test_the_projects_own_python_program_is_not_trusted(work, monkeypatch):
    for name in ("python.exe", "python3", "python"):
        (work / name).write_text("")
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(work / "none")]))
    assert python() == sys.executable
