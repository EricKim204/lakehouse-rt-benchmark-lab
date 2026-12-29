# Databricks notebook source
import re
from time import monotonic

from checks import validate
from generate import generate
from gold import build_manifest


def setup(spark, widgets):
    for name, default in (("catalog", ""), ("schema", ""), ("scale", "tiny"), ("seed", "42")):
        widgets.text(name, default)
    names = [widgets.get(key) for key in ("catalog", "schema")]
    if not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in names):
        raise ValueError("Expected simple catalog and schema identifiers")
    scale = widgets.get("scale")
    if scale not in {"tiny", "smoke", "sf0.01", "sf0.1", "sf1"}:
        raise ValueError("Invalid scale")
    arguments = (spark.sql, ".".join(names), scale, int(widgets.get("seed")), "spark")
    started = monotonic()
    generate(*arguments)
    counts = validate(*arguments)
    print(counts)
    print(build_manifest(*arguments, counts=counts, started=started))


setup(globals()["spark"], globals()["dbutils"].widgets)
