import pytest


@pytest.fixture
def work(tmp_path, monkeypatch):
    """An empty workspace, next to a folder whose name starts the same"""
    folder = tmp_path / "proj"
    folder.mkdir()
    (tmp_path / "proj-other").mkdir()
    (tmp_path / "proj-other" / "secret.txt").write_text("outside")
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch):
    for name in ("NVIDIA_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
