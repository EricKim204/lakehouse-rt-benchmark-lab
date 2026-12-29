import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import duckdb

from .checks import validate
from .generate import generate
from .gold import build_manifest


def prepare(directory):
    path = Path(directory) / 'finance.duckdb'
    if path.exists():
        return _prepare(path)
    with TemporaryDirectory(dir=directory) as staging:
        candidate = Path(staging) / path.name
        counts = _prepare(candidate)
        os.link(candidate, path)
        return counts


def _prepare(path):
    with duckdb.connect(str(path)) as database:
        arguments = (database.execute, 'main', 'tiny', 42, 'duckdb')
        started = monotonic()
        database.execute('BEGIN TRANSACTION')
        generate(*arguments, missing_only=True)
        counts = validate(*arguments)
        build_manifest(*arguments, counts=counts, started=started)
        database.execute('COMMIT')
        return counts


if __name__ == '__main__':
    print(prepare(os.environ['LAB_LOCAL_DIR']))
