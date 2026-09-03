from pathlib import Path

import pytest
from dotenv import dotenv_values

from evidence_first.cli import ask, benchmark, init_auth, render


def test_auth_setup_does_not_replace_existing_key_or_tokens(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("OPENROUTER_API_KEY=do-not-overwrite\nREADER_TOKEN=existing-reader\n")
    init_auth(env)
    values = dotenv_values(env)
    assert values["OPENROUTER_API_KEY"] == "do-not-overwrite"
    assert values["READER_TOKEN"] == "existing-reader"
    assert len(values["REVIEWER_TOKEN"]) >= 40
    initial = values["REVIEWER_TOKEN"]
    init_auth(env)
    assert dotenv_values(env)["REVIEWER_TOKEN"] == initial
    assert initial not in capsys.readouterr().out


async def test_demo_is_offline_even_with_live_mode_in_environment(monkeypatch):
    monkeypatch.setenv("APP_MODE", "live")
    result = await ask("Compare Chile and Peru inflation in 2023", live=False)
    assert result.mode == "fixture"
    assert result.status == "completed"
    output = render(result)
    assert "VALIDATED OBSERVATIONS" in output
    assert "fixture/no-model" in output


async def test_missing_year_is_explicitly_refused():
    result = await ask("Compare Chile and Peru inflation", live=False)
    assert result.status == "refused"
    assert result.answer.numbers == []


async def test_out_of_corpus_refusal():
    result = await ask("quantum dragons interstellar spaceship recipes", live=False)
    assert result.status == "refused"


def test_benchmark_is_labelled_fixture_only():
    report = benchmark(2)
    assert report["completed"] == 2
    assert report["kind"] == "offline_fixture_end_to_end"
    assert report["cost_usd"] == 0


def test_benchmark_is_bounded():
    with pytest.raises(ValueError):
        benchmark(10000)


def test_local_env_is_not_a_tracked_file():
    import subprocess

    result = subprocess.run(["git", "ls-files", ".env"], capture_output=True, text=True, check=True)
    assert not result.stdout.strip()
    assert Path(".env.example").is_file()
