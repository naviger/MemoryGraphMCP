"""Record a named check that a reviewed historical GitHub Actions job required to pass."""

import argparse

from pydantic import TypeAdapter, ValidationError

from app.config.settings import Settings
from app.domain.exceptions import ArchitectureGraphError
from app.domain.models import MemoryKey
from app.domain.project_changes import CommitSHA
from app.domain.test_runs import NamedTestResult, TestRunID
from app.repositories.factory import build_repository


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--run", required=True)
    parser.add_argument("--test-name", required=True)
    parser.add_argument("--test-path", required=True)
    parser.add_argument("--job-url", required=True)
    args = parser.parse_args()
    try:
        key = TypeAdapter(MemoryKey)
        result = NamedTestResult(name=args.test_name, status="passed", source_path=args.test_path,
                                 evidence_url=args.job_url)
        repository = build_repository(Settings(_env_file=None)).architecture
        saved = repository.record_reviewed_named_test(
            key.validate_python(args.project), key.validate_python(args.repository),
            TypeAdapter(CommitSHA).validate_python(args.commit), TypeAdapter(TestRunID).validate_python(args.run), result,
        )
    except (ArchitectureGraphError, ValidationError) as exc:
        parser.exit(1, f"Required-check evidence was not recorded: {exc}\n")
    print(saved.model_dump_json())


if __name__ == "__main__":
    main()
