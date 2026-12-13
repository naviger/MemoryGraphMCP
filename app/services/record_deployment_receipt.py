"""Operator entry point for the local deployment receipt collector."""

import json
import sys

from app.config.settings import get_settings
from app.domain.delivery_evidence import DeploymentReceiptInput
from app.repositories.factory import build_repository
from app.repositories.project_workspace import ProjectWorkspaceRepository


def main():
    raw = json.load(sys.stdin)
    workspace = ProjectWorkspaceRepository(build_repository(get_settings()).architecture)
    project = raw["project_key"]
    scope = workspace.graph.project_scope(project, strict_scope=True, include_details=False)
    components = [node for node in scope.entities if node.entity_type == "RuntimeComponent"]
    for item in raw["components"]:
        selected = item.pop("component")
        keys = {node.key for node in components if selected in {node.key, node.name}}
        if len(keys) != 1:
            raise ValueError(f"Select one existing runtime component in the receipt project: {selected}")
        item["component_key"] = keys.pop()
    deployment = workspace.record_deployment_receipt(DeploymentReceiptInput.model_validate(raw))
    print(f"Recorded deployment receipt {deployment.key} ({deployment.environment}): {deployment.revision.commit}")


if __name__ == "__main__":
    main()
