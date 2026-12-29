"""Record files, size and clustering keys for every table of a tier (results/layout_<tier>.json)."""
import json
import sys
from pathlib import Path

from common import CATALOG, LAYOUTS, TABLES, client, run_sql, schema

tier = sys.argv[1]
w = client()
out = {}
for lay in LAYOUTS:
    for t in TABLES:
        d = run_sql(w, f"DESCRIBE DETAIL {CATALOG}.{schema(tier, lay)}.{t}")[0]
        out[f"{lay}.{t}"] = {"files": int(d["numFiles"]), "mb": round(int(d["sizeInBytes"]) / 1e6),
                             "mean_file_mb": round(int(d["sizeInBytes"]) / int(d["numFiles"]) / 1e6, 1),
                             "clustering": d["clusteringColumns"], "auto": d.get("clusterByAuto")}
        print(lay, t, out[f"{lay}.{t}"])
Path(__file__).with_name("results").mkdir(exist_ok=True)
Path(__file__).with_name("results").joinpath(f"layout_{tier}.json").write_text(json.dumps(out, indent=1))
