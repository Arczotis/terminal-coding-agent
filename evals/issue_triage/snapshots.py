"""Fetch pinned public source trees. Only the Go source and documentation are exposed."""
import io
import json
import shutil
import subprocess
import tarfile
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path(tempfile.gettempdir()) / "gh-cli-triage-source"


def fetch(sha):
    target = CACHE / sha
    if target.is_dir():
        return target
    CACHE.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE) as tmp:
        root = Path(tmp) / "tree"
        root.mkdir()
        archive = subprocess.check_output([
            "curl", "-fsSL", "--retry", "3", "--max-time", "90",
            f"https://codeload.github.com/cli/cli/tar.gz/{sha}",
        ])
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            for item in tar:
                path = Path(*Path(item.name).parts[1:])
                if (not item.isfile() or path.suffix not in {".go", ".md"} or
                        path.is_absolute() or ".." in path.parts or
                        any(part.startswith(".") for part in path.parts)):
                    continue
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("wb") as out:
                    shutil.copyfileobj(tar.extractfile(item), out)
        if not (root / "pkg").is_dir():
            raise ValueError(f"Missing source in {sha}")
        try:
            root.rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return target


if __name__ == "__main__":
    cases = json.loads((HERE / "cases.json").read_text())
    with ThreadPoolExecutor(6) as pool:
        for path in pool.map(fetch, dict.fromkeys(c["sha"] for c in cases)):
            print(path.name, flush=True)
