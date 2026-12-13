from collections import defaultdict, deque

from pydantic import AwareDatetime, BaseModel, Field

from app.domain.architecture import RuntimeOutageEvidence
from app.domain.models import MemoryKey


class RuntimeItem(BaseModel):
    key: MemoryKey
    name: str


class RuntimeDependency(BaseModel):
    source_key: MemoryKey
    target_key: MemoryKey
    source: str
    confidence: float
    updated_at: AwareDatetime


class RuntimeOutageRecord(BaseModel):
    key: MemoryKey
    name: str
    source: str
    summary: str
    timestamp: AwareDatetime
    evidence: list[str]
    runtime_outage: RuntimeOutageEvidence


class RuntimeImpact(BaseModel):
    components: list[RuntimeItem]
    selected: MemoryKey | None
    dependencies: list[RuntimeDependency] = Field(default_factory=list)
    dependent_paths: list[list[RuntimeDependency]] = Field(default_factory=list)
    outages: list[RuntimeOutageRecord] = Field(default_factory=list)
    outages_truncated: bool = False


def dependent_paths(component: str, dependencies: list[RuntimeDependency]) -> list[list[RuntimeDependency]]:
    """Find shortest evidenced paths to the dependency, with each dependent shown once."""
    incoming: dict[str, list[RuntimeDependency]] = defaultdict(list)
    for edge in dependencies:
        incoming[edge.target_key].append(edge)
    queue = deque([(component, [])])
    visited = {component}
    paths = []
    while queue:
        target, path = queue.popleft()
        for edge in incoming[target]:
            if edge.source_key in visited:
                continue
            visited.add(edge.source_key)
            route = [edge, *path]
            paths.append(route)
            queue.append((edge.source_key, route))
    return paths
