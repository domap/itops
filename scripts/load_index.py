"""Create the itops index and bulk-load an NDJSON file, using the app's OpenSearch settings (.env).

Works for local / managed OpenSearch and for OpenSearch Serverless (ITOPS_OPENSEARCH_SERVICE=aoss):
  - Serverless rejects shard/replica settings and ?refresh, so those are dropped.
  - Serverless VECTORSEARCH collections reject custom document ids: pass --no-ids. Re-running then
    adds duplicates, so use --recreate to start clean.

Usage:
  uv run python scripts/load_index.py infra/opensearch/sample-bulk.ndjson [--recreate] [--no-ids]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from itops_agent.config import Settings
from itops_agent.retrieval.clients import OpenSearchBackend

MAPPING = Path(__file__).resolve().parents[1] / "infra/opensearch/index-mapping.json"


def index_body(serverless: bool) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(MAPPING.read_text())
    if serverless:
        idx = body["settings"]["index"]
        idx.pop("number_of_shards", None)
        idx.pop("number_of_replicas", None)
    return body


def bulk_lines(path: Path, index: str, keep_ids: bool) -> list[str]:
    raw = [ln for ln in path.read_text().splitlines() if ln.strip()]
    out = []
    for action_line, doc_line in zip(raw[0::2], raw[1::2], strict=True):
        meta = json.loads(action_line)["index"]
        meta["_index"] = index
        if not keep_ids:
            meta.pop("_id", None)
        out += [json.dumps({"index": meta}), doc_line]
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file", type=Path)
    ap.add_argument("--index", help="defaults to ITOPS_OPENSEARCH_INDEX")
    ap.add_argument("--recreate", action="store_true", help="delete the index first if it exists")
    ap.add_argument("--no-ids", action="store_true", help="let OpenSearch assign ids (Serverless vector collections)")
    args = ap.parse_args()

    s = Settings()
    index = args.index or s.opensearch_index
    serverless = s.opensearch_service == "aoss"
    client = OpenSearchBackend(s).raw
    print(f"target: {s.opensearch_host}:{s.opensearch_port} index={index} serverless={serverless}")

    exists = client.indices.exists(index=index)
    if exists and args.recreate:
        client.indices.delete(index=index)
        exists = False
        print("deleted existing index")
    if not exists:
        client.indices.create(index=index, body=index_body(serverless))
        print("created index")

    lines = bulk_lines(args.file, index, keep_ids=not args.no_ids)
    params = {} if serverless else {"refresh": "true"}
    resp = client.bulk(body="\n".join(lines) + "\n", params=params)
    failed = [i["index"] for i in resp["items"] if i["index"].get("error")]
    print(f"bulk: {len(resp['items'])} items, {len(failed)} failed")
    for f in failed[:5]:
        print("  ", f.get("_id"), f["error"].get("type"), str(f["error"].get("reason"))[:200])
    if serverless:
        print("Serverless makes new documents searchable after a short delay (about 10s).")


if __name__ == "__main__":
    main()
