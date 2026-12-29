"""The published study tables must be reproducible from the published request logs."""

import csv
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STUDY = ROOT / "studies/02-layout-ladder"


def test_ladder_report_rebuilds_offline(tmp_path):
    copy = tmp_path / "study"
    shutil.copytree(STUDY, copy, ignore=shutil.ignore_patterns("__pycache__"))
    published = (copy / "results/ladder_report.md").read_text()
    folders = re.findall(r"`(t\d+-[\w-]+)`", published)
    assert len(folders) == 3
    subprocess.run([sys.executable, "report_ladder.py", *(f"results/{f}" for f in folders)],
                   cwd=copy, check=True, capture_output=True)
    for name in ("ladder_report.md", "ladder_cells.csv", "ladder_bursts.json"):
        assert (copy / "results" / name).read_text() == (STUDY / "results" / name).read_text()


def test_published_results_hold_no_workspace_details():
    for config in (ROOT / "studies").glob("*/results/*/config.json"):
        assert not {"catalog", "serverless", "rt", "out"} & set(json.loads(config.read_text()))
    for log in (ROOT / "studies").glob("*/results/*/requests.csv"):
        assert "statement_id" not in next(csv.reader(log.open()))


def test_markdown_links_resolve():
    for doc in ROOT.rglob("*.md"):
        if {"node_modules", ".venv", ".local"} & set(doc.parts):
            continue
        for target in re.findall(r"\]\(([^)#]+)", doc.read_text()):
            if not target.startswith(("http://", "https://")):
                assert (doc.parent / target).exists(), (doc, target)
