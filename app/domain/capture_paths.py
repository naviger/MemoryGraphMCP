"""Host path policy shared by the desktop hook and capture worker."""

from pathlib import PurePosixPath


TEMPORARY_ROOTS = tuple(map(PurePosixPath, (
    "/tmp", "/private/tmp", "/var/tmp", "/private/var/tmp",
    "/var/folders", "/private/var/folders", "/dev/shm",
)))


def is_persistent_git_directory(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        path.is_absolute()
        and not value.startswith("//")
        and ".." not in path.parts
        and not any(path.is_relative_to(root) for root in TEMPORARY_ROOTS)
    )
