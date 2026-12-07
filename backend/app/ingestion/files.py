"""File discovery: walks a checkout and yields the files worth indexing."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import pathspec

SKIP_DIRS = {
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    "bower_components",
    "vendor",
    "third_party",
    "dist",
    "build",
    "out",
    "target",
    "bin",
    "obj",
    ".next",
    ".nuxt",
    ".svelte-kit",
    "__pycache__",
    ".venv",
    "venv",
    "env",
    ".tox",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "coverage",
    ".coverage",
    "htmlcov",
    ".idea",
    ".vscode",
    ".gradle",
    ".terraform",
    "site-packages",
}

SKIP_FILENAMES = {
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "poetry.lock",
    "uv.lock",
    "Cargo.lock",
    "composer.lock",
    "Gemfile.lock",
    "go.sum",
    "Pipfile.lock",
    "bun.lockb",
}

SKIP_SUFFIXES = (
    ".min.js",
    ".min.css",
    ".map",
    ".pyc",
    ".class",
    ".jar",
    ".dll",
    ".exe",
    ".so",
    ".dylib",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".ico",
    ".svg",
    ".webp",
    ".bmp",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".7z",
    ".woff",
    ".woff2",
    ".ttf",
    ".eot",
    ".mp3",
    ".mp4",
    ".mov",
    ".wav",
    ".db",
    ".sqlite",
    ".bin",
    ".pt",
    ".onnx",
    ".gguf",
    ".parquet",
    ".pkl",
    ".npy",
)

# extension -> (language, kind)
LANGUAGES: dict[str, tuple[str, str]] = {
    ".py": ("python", "code"),
    ".pyi": ("python", "code"),
    ".ts": ("typescript", "code"),
    ".tsx": ("tsx", "code"),
    ".mts": ("typescript", "code"),
    ".cts": ("typescript", "code"),
    ".js": ("javascript", "code"),
    ".jsx": ("javascript", "code"),
    ".mjs": ("javascript", "code"),
    ".cjs": ("javascript", "code"),
    ".java": ("java", "code"),
    ".kt": ("kotlin", "code"),
    ".go": ("go", "code"),
    ".cs": ("csharp", "code"),
    ".rs": ("rust", "code"),
    ".rb": ("ruby", "code"),
    ".php": ("php", "code"),
    ".c": ("c", "code"),
    ".h": ("c", "code"),
    ".cpp": ("cpp", "code"),
    ".hpp": ("cpp", "code"),
    ".cc": ("cpp", "code"),
    ".swift": ("swift", "code"),
    ".scala": ("scala", "code"),
    ".sql": ("sql", "code"),
    ".sh": ("bash", "code"),
    ".ps1": ("powershell", "code"),
    ".vue": ("vue", "code"),
    ".svelte": ("svelte", "code"),
    ".md": ("markdown", "doc"),
    ".mdx": ("markdown", "doc"),
    ".rst": ("rst", "doc"),
    ".txt": ("text", "doc"),
    ".adoc": ("asciidoc", "doc"),
    ".json": ("json", "config"),
    ".yaml": ("yaml", "config"),
    ".yml": ("yaml", "config"),
    ".toml": ("toml", "config"),
    ".xml": ("xml", "config"),
    ".ini": ("ini", "config"),
    ".cfg": ("ini", "config"),
    ".gradle": ("groovy", "config"),
    ".kts": ("kotlin", "config"),
    ".csproj": ("xml", "config"),
    ".tf": ("hcl", "config"),
    ".proto": ("protobuf", "code"),
    ".graphql": ("graphql", "code"),
    ".css": ("css", "code"),
    ".scss": ("scss", "code"),
    ".html": ("html", "code"),
    ".env.example": ("dotenv", "config"),
}

SPECIAL_FILES: dict[str, tuple[str, str]] = {
    "Dockerfile": ("dockerfile", "config"),
    "Makefile": ("make", "config"),
    "docker-compose.yml": ("yaml", "config"),
    "README": ("text", "doc"),
    "LICENSE": ("text", "doc"),
    "Jenkinsfile": ("groovy", "config"),
    "Procfile": ("text", "config"),
    "go.mod": ("gomod", "config"),
}

TEST_MARKERS = ("test", "tests", "__tests__", "spec", "specs")


@dataclass(frozen=True)
class SourceFile:
    path: str  # posix, relative to repo root
    abs_path: Path
    language: str | None
    kind: str
    size: int
    is_test: bool


def classify(rel_path: str) -> tuple[str | None, str]:
    p = PurePosixPath(rel_path)
    if p.name in SPECIAL_FILES:
        return SPECIAL_FILES[p.name]
    if p.name.startswith("Dockerfile"):
        return ("dockerfile", "config")
    lower = p.name.lower()
    for ext, info in LANGUAGES.items():
        if lower.endswith(ext):
            return info
    return (None, "other")


def is_test_path(rel_path: str) -> bool:
    p = PurePosixPath(rel_path.lower())
    if any(part in TEST_MARKERS for part in p.parts[:-1]):
        return True
    stem = p.name
    return (
        stem.startswith("test_")
        or "_test." in stem
        or ".test." in stem
        or ".spec." in stem
        or stem.endswith("tests.java")
        or stem.endswith("test.java")
    )


IGNORE_FILES = (".gitignore", ".archignore")  # .archignore: same syntax, indexing-only exclusions


def _load_gitignore(root: Path) -> pathspec.PathSpec | None:
    lines: list[str] = []
    for name in IGNORE_FILES:
        f = root / name
        if f.is_file():
            lines.extend(f.read_text(errors="ignore").splitlines())
    if not lines:
        return None
    try:
        return pathspec.PathSpec.from_lines("gitignore", lines)
    except Exception:  # noqa: BLE001
        return None


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def iter_source_files(root: Path, max_bytes: int) -> Iterator[SourceFile]:
    root = root.resolve()
    spec = _load_gitignore(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIP_DIRS
            and not d.startswith(".")
            and not (spec and spec.match_file(f"{rel_dir}/{d}/".lstrip("/")))
        )
        for name in sorted(filenames):
            rel = f"{rel_dir}/{name}".lstrip("/")
            abs_path = Path(dirpath) / name
            if abs_path.is_symlink():
                continue  # never follow links out of the checkout
            if name in SKIP_FILENAMES or name.lower().endswith(SKIP_SUFFIXES):
                continue
            if spec and spec.match_file(rel):
                continue
            try:
                size = abs_path.stat().st_size
            except OSError:
                continue
            if size == 0 or size > max_bytes:
                continue
            language, kind = classify(rel)
            if language is None and kind == "other":
                continue
            yield SourceFile(rel, abs_path, language, kind, size, is_test_path(rel))


def read_text(path: Path) -> str | None:
    data = path.read_bytes()
    if looks_binary(data):
        return None
    text = data.decode("utf-8", errors="replace")
    # minified / generated files: extremely long lines are useless for retrieval
    lines = text.splitlines()
    if lines and max(len(line) for line in lines) > 5000 and len(lines) < 20:
        return None
    return text


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
