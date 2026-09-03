from pathlib import Path


def test_container_does_not_copy_secrets_and_is_non_root():
    dockerfile = Path("Dockerfile").read_text()
    assert "COPY . " not in dockerfile
    assert "USER app" in dockerfile
    assert ".env" in Path(".dockerignore").read_text()
    assert '"--workers", "1"' in dockerfile


def test_eval_splits_are_tracked_not_private_outputs():
    assert Path("evals/datasets/dev.jsonl").is_file()
    assert Path("evals/datasets/frozen.jsonl").is_file()
    assert "evals/runs/" in Path(".gitignore").read_text()
