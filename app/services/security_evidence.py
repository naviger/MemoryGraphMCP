"""Answer package exposure from the latest recorded receipt in each environment."""

from app.domain.security_evidence import ExposureRow, package_matches


def package_exposure(project, delivery, package):
    rows = []
    for component in delivery.components:
        for evidence in component.receipts or [component.evidence]:
            fields = dict(project_key=project, component_key=component.key, component=component.name)
            if evidence is None:
                rows.append(ExposureRow(**fields, status="missing_receipt"))
                continue
            deployment = evidence.deployment
            fields.update(environment=deployment.environment, deployment_key=deployment.key,
                          revision=deployment.revision.commit, observed_at=deployment.verified_at)
            receipt = next((item for item in deployment.component_receipts
                            if item.component_key == component.key), None)
            if receipt is None:
                rows.append(ExposureRow(**fields, status="missing_receipt"))
                continue
            inventory = receipt.inventory
            if inventory is None:
                rows.append(ExposureRow(**fields, image_id=receipt.image_id, status="missing_inventory"))
                continue
            matches = sorted({purl for purl in inventory.packages
                              if package_matches(purl, package)})
            status = "present" if matches else "incomplete" if inventory.unidentified_components else "not_listed"
            rows.append(ExposureRow(**fields, image_id=receipt.image_id, sbom_sha256=inventory.sbom_sha256,
                                    sbom_url=inventory.source_url, status=status, matches=matches))
    return rows
