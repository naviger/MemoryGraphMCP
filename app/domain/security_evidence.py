"""Repository security policy and normalized software inventory evidence."""

from datetime import date
from fnmatch import fnmatchcase
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

from app.domain.keys import MemoryKey

POLICY_PATH = ".github/security-evidence.json"
ImageID = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]
PackageURL = Annotated[str, StringConstraints(max_length=500, pattern=r"^pkg:[a-z0-9.+-]+/[^\s]+$")]
PolicyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]
RepositoryPath = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,63}$")]


class SecurityRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    paths: list[RepositoryPath] = Field(min_length=1, max_length=20)
    rule: PolicyText
    rationale: PolicyText
    tests: list[PolicyText] = Field(default_factory=list, max_length=12)


class SecurityDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    paths: list[RepositoryPath] = Field(min_length=1, max_length=20)
    decision: PolicyText
    rationale: PolicyText
    owner: PolicyText
    effective_on: date
    expires_on: date | None = None
    approval_url: HttpUrl
    package: PackageURL | None = None

    @model_validator(mode="after")
    def validate_window(self):
        if self.expires_on and self.expires_on <= self.effective_on:
            raise ValueError("The expiration date must follow the effective date.")
        return self


class SecurityPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    rules: list[SecurityRule] = Field(default_factory=list, max_length=40)
    decisions: list[SecurityDecision] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def unique_ids(self):
        ids = [row.id for row in [*self.rules, *self.decisions]]
        if len(ids) != len(set(ids)):
            raise ValueError("Security policy IDs must be unique.")
        return self


def matched_paths(patterns, paths):
    # Match full Git-relative paths, including nested files under a directory pattern.
    return sorted(path for path in paths if any(fnmatchcase(path, rule) for rule in patterns))


class ImageInventory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    image_id: ImageID
    sbom_sha256: ImageID
    source_url: HttpUrl | None = None
    packages: list[PackageURL] = Field(max_length=12_000)
    unidentified_components: int = Field(ge=0)


class ExposureRow(BaseModel):
    project_key: MemoryKey
    component_key: MemoryKey
    component: str
    environment: str | None = None
    deployment_key: MemoryKey | None = None
    revision: str | None = None
    observed_at: AwareDatetime | None = None
    image_id: ImageID | None = None
    sbom_sha256: ImageID | None = None
    sbom_url: HttpUrl | None = None
    status: Literal["present", "not_listed", "incomplete", "missing_inventory", "missing_receipt"]
    matches: list[PackageURL] = Field(default_factory=list)


def package_identity(purl):
    """Return package name and optional version for a normalized Package URL."""
    return purl.split("#", 1)[0].split("?", 1)[0]


def package_matches(purl, query):
    if "?" in query or "#" in query:
        return purl == query
    identity = package_identity(purl)
    return identity == query or ("@" not in query and identity.startswith(query + "@"))
