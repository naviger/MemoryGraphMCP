"""Reclassify architecture edges whose existing evidence establishes their meaning."""

import argparse
from collections import Counter

from app.config.settings import get_settings
from app.domain.architecture import ArchitectureLink
from app.repositories.factory import build_repository


def migrate(graph, *, apply=False):
    counts = Counter()
    with graph._transaction(with_events=True, write_edges=True) as tx:
        entities = tx.collection(graph._entities)
        nodes = {node["_key"]: node for node in entities.all()}
        for event in tx.collection(graph._events).find({"event_type": "test.run.finished"}):
            node = nodes.get(event["_key"])
            if not node or node["entity_type"] != "TestRun":
                continue
            basis = event["payload"].get("revision_basis", "artifact")
            if basis == node.get("revision_basis"):
                continue
            counts["test_run_revision_basis"] += 1
            if apply:
                entities.update({"_key": node["_key"], "revision_basis": basis})
        collection = tx.collection(graph._edges)
        edges = list(collection.all())
        outcomes = {
            (edge["source_key"], edge["target_key"]): edge
            for edge in edges if edge["relationship_type"] == "produced"
            and nodes.get(edge["source_key"], {}).get("entity_type") == "Task"
            and nodes.get(edge["target_key"], {}).get("entity_type") == "Observation"
            and (nodes[edge["target_key"]].get("kind") == "task_outcome"
                 or (nodes[edge["target_key"]].get("source") == "project-workspace"
                     and edge["source"] == "project-workspace"))
        }
        about_pairs = {
            (edge["source_key"], edge["target_key"]) for edge in edges
            if edge["relationship_type"] == "about"
        }

        def write(old, left, right, kind, *, replace=True):
            counts[kind] += 1
            if not apply:
                return
            payload = graph._edge_payload(ArchitectureLink(
                source_key=left, target_key=right, relationship_type=kind,
                source=old["source"], confidence=old["confidence"],
            ), old["created_at"])
            for field in ("updated_at", "cited_code", "source_revision"):
                if field in old:
                    payload[field] = old[field]
            collection.insert(payload, overwrite_mode="ignore")
            if replace:
                collection.delete(old["_key"])

        for edge in edges:
            left, right = edge["source_key"], edge["target_key"]
            if left not in nodes or right not in nodes:
                continue
            a, b = nodes[left], nodes[right]
            types = a["entity_type"], b["entity_type"]
            kind, source = edge["relationship_type"], edge["source"]
            if kind == "defines" and types[0] == "Project":
                write(edge, right, left, "belongs_to_project")
            elif (kind == "references" and types == ("Deployment", "RuntimeComponent")
                  and source == "project-workspace"):
                write(edge, left, right, "deploys")
            elif (kind == "uses" and types == ("RuntimeComponent", "RuntimeComponent")
                  and source.split(":", 1)[0] in {"memorygraphmcp-inventory", "sextant-runtime-inventory"}):
                write(edge, left, right, "depends_on")
            elif (kind == "references" and types == ("Task", "Task")
                  and right in a.get("metadata", {}).get("blocked_by_task_keys", [])):
                write(edge, left, right, "blocked_by")
            elif kind == "related_to":
                if source in {"user-requested project repository registration",
                              "user-confirmed Sextant project and repository association"}:
                    if types == ("Project", "Repository") and b.get("role") == "source":
                        write(edge, right, left, "belongs_to_project")
                        continue
                    if types == ("Repository", "Project") and a.get("role") == "source":
                        write(edge, left, right, "belongs_to_project")
                        continue
                if types[1] == "Observation":
                    left, right, a = right, left, b
                if a["entity_type"] == "Observation" and (
                    (right, left) in outcomes or right in a.get("subject_entity_keys", [])
                    or right in a.get("metadata", {}).get("subject_entity_keys", [])
                ):
                    write(edge, left, right, "about")
                    about_pairs.add((left, right))

        for (task, outcome), edge in outcomes.items():
            if (outcome, task) not in about_pairs:
                write(edge, outcome, task, "about", replace=False)
    return dict(sorted(counts.items()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Apply the migration. Default is a dry run.")
    args = parser.parse_args()
    graph = build_repository(get_settings()).architecture
    print(migrate(graph, apply=args.apply))
