"""Read a repository revision into a test-owned, writable source copy."""

import subprocess
import tarfile
from pathlib import Path


def repository_snapshot(repository, revision, destination):
    repo = Path(repository).resolve(strict=True)
    destination.mkdir()
    archive = destination.with_suffix(".tar")
    subprocess.run(["git", "archive", f"--output={archive}", revision],
                   cwd=repo, check=True, timeout=60)
    try:
        with tarfile.open(archive) as stream:
            stream.extractall(destination, filter="data")
    finally:
        archive.unlink()
    return destination
