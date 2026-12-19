import pytest

@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    from plugins.pi_router import router
    router._length_demoted.clear()
    for k in ("SIMHOURS_WORKDIR", "SIMHOURS_GIT_REMOTE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SIMHOURS_WORKDIR", str(tmp_path))
    monkeypatch.setenv("HOLDOUTS_DIR", str(tmp_path / "holdouts"))
    monkeypatch.setenv("PY_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EXAMINER_MODEL", "fake-examiner")
    monkeypatch.setenv("EXAMINER_REVIEW_MODEL", "fake-reviewer")
