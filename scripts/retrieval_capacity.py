"""Check vector consistency or benchmark retrieval on a disposable synthetic corpus."""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from random import Random
from time import perf_counter
from urllib.parse import urlsplit
from uuid import uuid4

from arango import ArangoClient

from app.config.settings import Settings
from app.domain.models import MemorySearchRequest
from app.repositories.factory import build_repository


def compare_vector_index(database, documents, probes, dimension):
    started = perf_counter()
    documents.add_index({
        "type": "vector", "fields": ["embedding"],
        "params": {"metric": "cosine", "dimension": dimension, "nLists": 16, "defaultNProbe": 4},
    })
    build_seconds = round(perf_counter() - started, 3)
    timings = {"exact": [], "indexed": []}
    recall = []
    for probe in probes:
        results = {}
        for mode, expression in (("exact", "COSINE_SIMILARITY"), ("indexed", "APPROX_NEAR_COSINE")):
            started = perf_counter()
            results[mode] = set(database.aql.execute(f"""
                FOR doc IN @@docs
                    SORT {expression}(doc.embedding, @probe) DESC
                    LIMIT 10
                    RETURN doc._key
            """, bind_vars={"@docs": documents.name, "probe": probe}))
            timings[mode].append((perf_counter() - started) * 1000)
        recall.append(len(results["exact"] & results["indexed"]) / 10)
    return {"queries": len(probes), "build_seconds": build_seconds,
            "mean_recall_at_10": round(sum(recall) / len(recall), 3),
            "p95_ms": {mode: round(sorted(values)[ceil(len(values) * 0.95) - 1], 2)
                       for mode, values in timings.items()}}


def benchmark(settings: Settings, sizes: list[int], workers: int, samples: int, compare_index: bool) -> dict:
    repository = build_repository(settings)
    repository.ensure_storage_ready()
    database = repository.database
    documents = database.collection(settings.arango_documents_collection)
    vectors = database.collection(settings.arango_vectors_collection)
    random = Random(31415)
    dimension = settings.embedding_dimension

    def vector():
        return [round(random.uniform(-1, 1), 5) for _ in range(dimension)]

    probe = vector()
    profile = {"embedding_provider": "synthetic", "embedding_model": "capacity-fixture", "embedding_version": "1"}
    request = MemorySearchRequest(query="review", limit=10, embedding=probe, **profile)
    rows = []
    count = 0
    for size in sizes:
        for start in range(count, size, 200):
            batch = [
                dict(_key=f"doc-{index:07}", title=f"Review {index}", kind="memory",
                     content="A synthetic architecture record for a retrieval capacity check.",
                     embedding=probe if index == 0 else vector(), **profile)
                for index in range(start, min(size, start + 200))
            ]
            for collection in (documents, vectors):
                result = collection.import_bulk(batch)
                if result["errors"] or result["created"] != len(batch):
                    raise RuntimeError(f"Failed to seed {collection.name}: {result}")
        count = size
        for name in ("semantic", "hybrid"):
            method = getattr(repository, f"{name}_search")

            def measure(_):
                started = perf_counter()
                hits = method(request.model_copy(update={"mode": name}))
                if not hits or hits[0].document.key != "doc-0000000" or any(hit.fallback_used for hit in hits):
                    raise RuntimeError(f"Unexpected {name} result at {size} records")
                return (perf_counter() - started) * 1000

            measure(0)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                durations = sorted(pool.map(measure, range(samples)))
            rows.append({"records": size, "mode": name, "workers": workers, "samples": samples,
                         "p50_ms": round(durations[ceil(samples * 0.50) - 1], 2),
                         "p95_ms": round(durations[ceil(samples * 0.95) - 1], 2)})

    parity = repository.vector_consistency()
    if parity["embedded_documents"] != count or not all(
        parity[field] == 0 for field in ("missing_vectors", "mismatched_vectors", "unexpected_vectors")
    ):
        raise RuntimeError("The synthetic documents and vector collection disagree")
    result = {"dimension": dimension, "vector_consistency": parity, "measurements": rows}
    if compare_index:
        result["vector_index"] = compare_vector_index(database, documents, [vector() for _ in range(samples)], dimension)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("integrity", help="Read-only check of the configured database")
    synthetic = commands.add_parser("benchmark", help="Create a disposable corpus on a loopback ArangoDB")
    synthetic.add_argument("--host", required=True)
    synthetic.add_argument("--sizes", nargs="+", default=[100, 1000, 5000], type=int)
    synthetic.add_argument("--workers", default=4, type=int)
    synthetic.add_argument("--samples", default=20, type=int)
    synthetic.add_argument("--compare-index", action="store_true")
    args = parser.parse_args()
    if args.command == "integrity":
        settings = Settings(_env_file=None)
        report = build_repository(settings).vector_consistency()
        print(json.dumps(report, indent=2))
        if any(report[key] for key in ("missing_vectors", "mismatched_vectors", "unexpected_vectors")):
            raise SystemExit(1)
        return

    sizes = sorted(set(args.sizes))
    if sizes[0] < 1 or args.workers < 1 or args.samples < 1:
        parser.error("Sizes, workers, and samples must be positive")
    if args.compare_index and sizes[-1] < 1000:
        parser.error("Compare the vector index with at least 1,000 records")
    host = urlsplit(args.host)
    if host.scheme != "http" or host.hostname not in {"localhost", "127.0.0.1", "::1"} or not host.port:
        parser.error("Use a disposable ArangoDB instance on an explicit loopback port")
    password = os.environ["MGMCP_CAPACITY_ARANGO_PASSWORD"]
    system = ArangoClient(hosts=args.host).db("_system", username="root", password=password)
    name = f"mgmcp_capacity_{uuid4().hex}"
    system.create_database(name)
    try:
        settings = Settings(_env_file=None, auth_required=False, ARANGO_HOST=args.host,
                            ARANGO_DATABASE=name, ARANGO_USERNAME="root", ARANGO_PASSWORD=password,
                            embedding_provider="deterministic", embedding_dimension=768)
        print(json.dumps(benchmark(settings, sizes, args.workers, args.samples, args.compare_index), indent=2))
    finally:
        system.delete_database(name)


if __name__ == "__main__":
    main()
