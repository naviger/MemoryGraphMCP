from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class IndexingEntity:
    collection: str
    key: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class IndexingEdge:
    collection: str
    from_id: str
    to_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class IndexingBundle:
    entities: list[IndexingEntity]
    edges: list[IndexingEdge]


class CodeIndexingPipeline:
    """Incremental code indexing for code graph collections.

    This pipeline intentionally stores embeddings for summaries and contracts only,
    not full source files, to control token and storage costs.
    """

    TS_IMPORT_RE = re.compile(r"^\s*import\s+.*?from\s+['\"](?P<module>[^'\"]+)['\"]", re.MULTILINE)
    TS_EXPORT_COMPONENT_RE = re.compile(
        r"(?:export\s+default\s+function\s+(?P<name1>[A-Z][A-Za-z0-9_]*)|"
        r"export\s+const\s+(?P<name2>[A-Z][A-Za-z0-9_]*)\s*=)",
        re.MULTILINE,
    )

    def build_bundle(self, repo_name: str, root_path: Path) -> IndexingBundle:
        entities: list[IndexingEntity] = []
        edges: list[IndexingEdge] = []

        repo_key = self._stable_key(f"repo:{repo_name}")
        repo_id = f"repositories/{repo_key}"
        entities.append(
            IndexingEntity(
                collection="repositories",
                key=repo_key,
                payload={
                    "name": repo_name,
                    "path": str(root_path),
                    "summary": f"Repository for {repo_name}",
                    "memory_links": [],
                },
            )
        )

        for file_path in root_path.rglob("*"):
            if file_path.is_dir():
                continue
            if file_path.suffix not in {".py", ".ts", ".tsx", ".js", ".jsx"}:
                continue

            file_rel = file_path.relative_to(root_path).as_posix()
            file_key = self._stable_key(f"file:{file_rel}")
            file_id = f"files/{file_key}"
            source = file_path.read_text(encoding="utf-8", errors="ignore")

            entities.append(
                IndexingEntity(
                    collection="files",
                    key=file_key,
                    payload={
                        "name": file_path.name,
                        "path": file_rel,
                        "summary": self._summarize_file(source, file_path.suffix),
                        "repository": repo_name,
                        "memory_links": [],
                    },
                )
            )
            edges.append(
                IndexingEdge(
                    collection="CONTAINS",
                    from_id=repo_id,
                    to_id=file_id,
                    payload={"relation": "CONTAINS"},
                )
            )

            if file_path.suffix == ".py":
                py_entities, py_edges = self._parse_python_file(repo_name, file_rel, source, file_id)
                entities.extend(py_entities)
                edges.extend(py_edges)
            else:
                ts_entities, ts_edges = self._parse_ts_family_file(repo_name, file_rel, source, file_id)
                entities.extend(ts_entities)
                edges.extend(ts_edges)

        return IndexingBundle(entities=entities, edges=edges)

    def build_embedding_payloads(self, bundle: IndexingBundle) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        for entity in bundle.entities:
            summary = str(entity.payload.get("summary", "")).strip()
            if not summary:
                continue
            payloads.append(
                {
                    "entity_id": f"{entity.collection}/{entity.key}",
                    "text": summary,
                    "embedding_kind": "summary",
                }
            )

            if entity.collection == "api_contracts":
                payloads.append(
                    {
                        "entity_id": f"{entity.collection}/{entity.key}",
                        "text": self._contract_embedding_text(entity.payload),
                        "embedding_kind": "api_contract",
                    }
                )

        return payloads

    def _parse_python_file(
        self,
        repo_name: str,
        file_rel: str,
        source: str,
        file_id: str,
    ) -> tuple[list[IndexingEntity], list[IndexingEdge]]:
        entities: list[IndexingEntity] = []
        edges: list[IndexingEdge] = []

        try:
            tree = ast.parse(source)
        except SyntaxError:
            return entities, edges

        module_key = self._stable_key(f"module:{file_rel}")
        module_id = f"modules/{module_key}"
        entities.append(
            IndexingEntity(
                collection="modules",
                key=module_key,
                payload={
                    "name": Path(file_rel).stem,
                    "path": file_rel,
                    "summary": "Python module",
                    "repository": repo_name,
                },
            )
        )
        edges.append(IndexingEdge(collection="CONTAINS", from_id=file_id, to_id=module_id, payload={"relation": "CONTAINS"}))

        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                class_key = self._stable_key(f"class:{file_rel}:{node.name}")
                class_id = f"classes/{class_key}"
                entities.append(
                    IndexingEntity(
                        collection="classes",
                        key=class_key,
                        payload={
                            "name": node.name,
                            "path": file_rel,
                            "summary": f"Class {node.name} in {file_rel}",
                            "repository": repo_name,
                        },
                    )
                )
                edges.append(IndexingEdge(collection="CONTAINS", from_id=module_id, to_id=class_id, payload={"relation": "CONTAINS"}))

            if isinstance(node, ast.FunctionDef):
                fn_key = self._stable_key(f"function:{file_rel}:{node.name}")
                fn_id = f"functions/{fn_key}"
                entities.append(
                    IndexingEntity(
                        collection="functions",
                        key=fn_key,
                        payload={
                            "name": node.name,
                            "path": file_rel,
                            "summary": f"Function {node.name} in {file_rel}",
                            "repository": repo_name,
                        },
                    )
                )
                edges.append(IndexingEdge(collection="CONTAINS", from_id=module_id, to_id=fn_id, payload={"relation": "CONTAINS"}))

            if isinstance(node, ast.Import):
                for alias in node.names:
                    dep_key = self._stable_key(f"module-ref:{alias.name}")
                    dep_id = f"modules/{dep_key}"
                    edges.append(
                        IndexingEdge(
                            collection="IMPORTS",
                            from_id=module_id,
                            to_id=dep_id,
                            payload={"relation": "IMPORTS", "module": alias.name},
                        )
                    )

            if isinstance(node, ast.ImportFrom) and node.module:
                dep_key = self._stable_key(f"module-ref:{node.module}")
                dep_id = f"modules/{dep_key}"
                edges.append(
                    IndexingEdge(
                        collection="IMPORTS",
                        from_id=module_id,
                        to_id=dep_id,
                        payload={"relation": "IMPORTS", "module": node.module},
                    )
                )

        return entities, edges

    def _parse_ts_family_file(
        self,
        repo_name: str,
        file_rel: str,
        source: str,
        file_id: str,
    ) -> tuple[list[IndexingEntity], list[IndexingEdge]]:
        entities: list[IndexingEntity] = []
        edges: list[IndexingEdge] = []

        module_key = self._stable_key(f"module:{file_rel}")
        module_id = f"modules/{module_key}"
        entities.append(
            IndexingEntity(
                collection="modules",
                key=module_key,
                payload={
                    "name": Path(file_rel).stem,
                    "path": file_rel,
                    "summary": "TypeScript/JavaScript module",
                    "repository": repo_name,
                },
            )
        )
        edges.append(IndexingEdge(collection="CONTAINS", from_id=file_id, to_id=module_id, payload={"relation": "CONTAINS"}))

        for match in self.TS_IMPORT_RE.finditer(source):
            module_ref = match.group("module")
            dep_key = self._stable_key(f"module-ref:{module_ref}")
            dep_id = f"modules/{dep_key}"
            edges.append(
                IndexingEdge(
                    collection="IMPORTS",
                    from_id=module_id,
                    to_id=dep_id,
                    payload={"relation": "IMPORTS", "module": module_ref},
                )
            )

        for match in self.TS_EXPORT_COMPONENT_RE.finditer(source):
            component_name = match.group("name1") or match.group("name2")
            component_key = self._stable_key(f"component:{file_rel}:{component_name}")
            component_id = f"components/{component_key}"
            entities.append(
                IndexingEntity(
                    collection="components",
                    key=component_key,
                    payload={
                        "name": component_name,
                        "path": file_rel,
                        "summary": f"UI component {component_name}",
                        "repository": repo_name,
                        "memory_links": [],
                    },
                )
            )
            edges.append(IndexingEdge(collection="CONTAINS", from_id=module_id, to_id=component_id, payload={"relation": "CONTAINS"}))

        return entities, edges

    @staticmethod
    def _summarize_file(source: str, suffix: str) -> str:
        lines = [line.strip() for line in source.splitlines() if line.strip()]
        preview = " ".join(lines[:4])[:240]
        if suffix in {".tsx", ".jsx"}:
            return f"UI source file. Preview: {preview}"
        if suffix in {".ts", ".js"}:
            return f"Client module source. Preview: {preview}"
        return f"Python source module. Preview: {preview}"

    @staticmethod
    def _contract_embedding_text(payload: dict[str, Any]) -> str:
        route = payload.get("route", "")
        method = payload.get("method", "")
        req = payload.get("request_schema", {})
        res = payload.get("response_schema", {})
        return f"API {method} {route} request={req} response={res}"

    @staticmethod
    def _stable_key(value: str) -> str:
        return hashlib.sha1(value.encode("utf-8"), usedforsecurity=False).hexdigest()
