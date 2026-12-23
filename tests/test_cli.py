from __future__ import annotations

import json
from pathlib import Path

import pytest

from l1check import samples
from l1check.cli import main
from l1check.config import Settings, get_settings


def _args(name: str) -> list[str]:
    spec, folder = samples.load(name), samples.ROOT / name
    docs = [f"{folder / d['file']}:{d['originals']}+{d['copies']}" for d in spec["documents"]]
    return ["examine", str(folder / spec["credit"]), *docs, "--presented", spec["presentation_date"], "--offline"]


@pytest.mark.parametrize(("name", "code"), [("clean", 0), ("discrepant", 1)])
def test_examine(name: str, code: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    outs = [tmp_path / f"r.{x}" for x in ("html", "json", "csv", "txt")]
    assert main(_args(name) + [a for o in outs for a in ("--out", str(o))]) == code
    assert all(o.stat().st_size > 100 for o in outs)
    assert json.loads(outs[1].read_text())["outcome"] == ("clean" if code == 0 else "discrepant")
    assert ("DISCREPANCY" in capsys.readouterr().out) == bool(code)


def test_examine_needing_a_person() -> None:
    args = [a.rsplit(":", 1)[0] if "bill_of_lading" in a else a for a in _args("clean")]
    assert main(args) == 3


def test_errors(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["examine", "missing.txt", "also-missing.pdf"]) == 2
    assert "error:" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["examine", "a", "b", "--presented", "tomorrow"])


def test_small_commands(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["rules"]) == 0
    assert "TR-06" in capsys.readouterr().out
    assert main(["demo"]) == 1
    capsys.readouterr()
    assert main(["credit", str(samples.ROOT / "clean" / "credit.txt")]) == 0
    assert json.loads(capsys.readouterr().out)["number"] == "GTB/LC/26/004417"


def test_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("L1CHECK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("L1CHECK_NEW_PASSWORD", "a long password")
    get_settings.cache_clear()
    try:
        assert main(["migrate"]) == 0
        assert main(["create-user", "z@example.com", "--name", "Z"]) == 0
        assert main(["create-user", "z@example.com"]) == 2
        assert main(["reset-password", "z@example.com"]) == 0
        assert main(["reset-password", "nobody@example.com"]) == 2
    finally:
        get_settings.cache_clear()


def test_production_needs_https(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="https"):
        Settings(_env_file=None, env="production", data_dir=tmp_path, base_url="http://x.example")  # type: ignore[call-arg]


def test_csv_cells_cannot_start_a_formula() -> None:
    from l1check.reports.export import _safe_cell

    for bad in ("=1+1", "+1", "-1", "@SUM(A1)", "\t=1"):
        assert _safe_cell(bad).startswith("'")


def test_postgres_models_compile() -> None:
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateTable

    from l1check.db import Base

    for table in Base.metadata.sorted_tables:
        assert str(CreateTable(table).compile(dialect=postgresql.dialect()))
