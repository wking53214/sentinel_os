"""The README's "Try it in five minutes" section is true as written.

An outsider's first contact with this repository is that section. It names a
command, a data file, and what the command prints. These tests read the
section from README.md, run its two fair_lending_test commands (output sent to
a temporary folder) and check the file exists and the printed results match
the prose, so a rename or a changed result fails here instead of in a
stranger's terminal. The demo needs no database, Redis or network.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
KERNEL = REPO / "sentinel_os"
HEADING = "## Try it in five minutes (no database needed)"


def _section():
    text = (REPO / "README.md").read_text(encoding="utf-8")
    assert HEADING in text, "the README lost its Try it section"
    section = text.split(HEADING, 1)[1]
    return section.split("\n## ", 1)[0]


def _demo_commands(section):
    block = re.search(r"```bash\n(.*?)```", section, re.S).group(1)
    return [line for line in block.splitlines() if "fair_lending_test.py" in line]


def _run(command, tmp_path):
    """Run a README command from sentinel_os/ with its output in tmp_path."""
    args = command.split()[1:]  # drop the leading python3
    args = [str(tmp_path / "demo_report") if a == "demo_report" else a for a in args]
    args = [str(tmp_path / "demo_report.json") if a == "demo_report.json" else a for a in args]
    env = {k: v for k, v in os.environ.items() if k != "SENTINEL_REPORT_SIGNING_KEY"}
    return subprocess.run([sys.executable, *args], cwd=KERNEL, env=env,
                          capture_output=True, text=True, timeout=120)


def test_the_section_names_two_demo_commands_and_a_real_data_file():
    commands = _demo_commands(_section())
    assert len(commands) == 2
    csv = re.search(r"(\S+\.csv)", commands[0]).group(1)
    assert (KERNEL / csv).resolve().is_file()


def test_the_printed_results_match_the_prose(tmp_path):
    section = _section()
    first, second = _demo_commands(section)
    result = _run(first, tmp_path)
    assert result.returncode == 0, result.stderr
    for line in ("overall: flag", "approval_rate_by_group: not_evaluated",
                 "approval_rate_by_geography: flag", "denial_reason_specificity: pass"):
        assert line in result.stdout, line
        assert line in section, line
    assert (tmp_path / "demo_report.json").is_file()
    assert (tmp_path / "demo_report.md").is_file()

    verified = _run(second, tmp_path)
    # Exit 2 is the documented code for "intact but never signed"; 0 is signed and verified.
    assert verified.returncode == 2, verified.stderr
    assert "exits with code 2" in section
    assert "unsigned_intact: digest matches; the report was never signed" in verified.stdout
    assert "unsigned_intact: digest matches; the report was never signed" in section
