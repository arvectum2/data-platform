"""Guard the current declared Python policy without inspecting a live environment."""
from pathlib import Path
import re
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def test_default_python_and_frozen_lock_match_declared_support():
    target = (ROOT / ".python-version").read_text().strip()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    lock = tomllib.loads((ROOT / "uv.lock").read_text())
    assert target == "3.15.3"
    assert project["project"]["requires-python"] == lock["requires-python"] == ">=3.11"


def test_ci_covers_declared_python_support_and_frozen_default():
    target = (ROOT / ".python-version").read_text().strip()
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    matrix = re.search(r'^\s+python-version: \[(.+)\]$', ci, re.MULTILINE)
    assert matrix is not None
    versions = re.findall(r'"(3\.\d+)"', matrix.group(1))
    assert versions == ["3.11", "3.12", "3.13", "3.14", "3.15"]
    assert ".".join(target.split(".")[:2]) in versions

    assert _has_exact_frozen_job(ci, target)


def _has_exact_frozen_job(ci: str, target: str) -> bool:
    """Guard the small frozen job as a unit, including execution order.

    This is a deliberately narrow textual contract for this workflow, not
    a general YAML or shell interpreter. Ignore blank lines, not commands.
    """
    jobs = re.split(r"(?m)^  ([A-Za-z0-9_-]+):[ \t]*\n", ci)
    matches = [jobs[i + 1] for i in range(1, len(jobs), 2)
               if jobs[i] == "locked-reproducibility"]
    if len(matches) != 1:
        return False
    expected = f"""    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7.0.1
      - uses: actions/setup-python@v7.1.0
        with:
          python-version: "{target}"
      - name: Install pinned uv
        run: python -m pip install uv==0.13.13
      - name: Reproduce frozen environment
        run: |
          uv sync --python {target} --frozen --extra dev
          uv pip install --python .venv/bin/python -e ./sdk/python
      - name: Verify frozen lock and tests
        run: |
          uv lock --check
          .venv/bin/python scripts/check_dependency_lock.py
          .venv/bin/python -m ruff check src tests sdk/python/src scripts
          .venv/bin/python -m pytest
"""
    return [line for line in matches[0].splitlines() if line.strip()] == expected.splitlines()


def test_uv_install_guard_rejects_wrong_pin_and_comment():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    target = "3.15.3"
    step = (
        "      - name: Install pinned uv\n"
        "        run: python -m pip install uv==0.13.13\n"
    )
    assert ci.count(step) == 1
    assert _has_exact_frozen_job(ci, target)
    for wrong in (
        ci.replace(step, step.replace("0.13.13", "0.13.130")),
        ci.replace(step, step.replace("0.13.13", "0.13.14")),
        ci.replace(step, step.replace("0.13.13", "0.13.14 # python -m pip install uv==0.13.13")),
        ci.replace(step, step.replace("run:", "# run:")),
        ci.replace(step, step.replace("run:", "run: echo")),
        ci.replace(step, step + step),
        ci.replace(step, step.replace("Install pinned uv", "Other step")),
        ci.replace(step, step.replace("Install pinned uv", "Install uv").replace(
            "0.13.13", "0.13.14"
        )) + "\n  other-job:\n    runs-on: ubuntu-latest\n    steps:\n" + step,
        ci.replace(step, step + "      - name: Update uv\n"
                   "        run: python -m pip install uv==0.13.14\n"),
    ):
        assert not _has_exact_frozen_job(wrong, target)
    assert _has_exact_frozen_job(
        ci + "\n  other-job:\n    runs-on: ubuntu-latest\n    steps:\n" + step, target
    )
