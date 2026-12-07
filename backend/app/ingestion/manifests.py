"""Dependency manifest parsers (npm, PyPI, Maven, Gradle, Go, NuGet, Cargo)."""

from __future__ import annotations

import json
import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class PackageDep:
    ecosystem: str
    name: str
    version: str | None
    scope: str
    manifest_path: str


_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*(.*)$")


def _pep508(spec: str) -> tuple[str, str | None] | None:
    spec = spec.split(";")[0].strip()
    m = _REQ_LINE.match(spec)
    if not m:
        return None
    version = m.group(3).strip() or None
    return m.group(1), version


def parse_package_json(path: str, text: str) -> list[PackageDep]:
    data = json.loads(text)
    out = []
    for key, scope in (
        ("dependencies", "prod"),
        ("devDependencies", "dev"),
        ("peerDependencies", "peer"),
        ("optionalDependencies", "optional"),
    ):
        for name, ver in (data.get(key) or {}).items():
            out.append(PackageDep("npm", name, str(ver), scope, path))
    return out


def parse_requirements(path: str, text: str) -> list[PackageDep]:
    scope = "dev" if re.search(r"dev|test|lint", PurePosixPath(path).name) else "prod"
    out = []
    for line in text.splitlines():
        line = line.split("#")[0].strip()
        if not line or line.startswith(("-", "git+", "http")):
            continue
        parsed = _pep508(line)
        if parsed:
            out.append(PackageDep("pypi", parsed[0], parsed[1], scope, path))
    return out


def parse_pyproject(path: str, text: str) -> list[PackageDep]:
    data = tomllib.loads(text)
    out: list[PackageDep] = []
    project = data.get("project", {})
    for spec in project.get("dependencies", []) or []:
        if (p := _pep508(spec)) is not None:
            out.append(PackageDep("pypi", p[0], p[1], "prod", path))
    for specs in (project.get("optional-dependencies") or {}).values():
        for spec in specs:
            if (p := _pep508(spec)) is not None:
                out.append(PackageDep("pypi", p[0], p[1], "optional", path))
    for specs in (data.get("dependency-groups") or {}).values():
        for spec in specs:
            if isinstance(spec, str) and (p := _pep508(spec)) is not None:
                out.append(PackageDep("pypi", p[0], p[1], "dev", path))
    poetry = data.get("tool", {}).get("poetry", {})
    for name, ver in (poetry.get("dependencies") or {}).items():
        if name.lower() != "python":
            out.append(PackageDep("pypi", name, ver if isinstance(ver, str) else None, "prod", path))
    for group in (poetry.get("group") or {}).values():
        for name, ver in (group.get("dependencies") or {}).items():
            out.append(PackageDep("pypi", name, ver if isinstance(ver, str) else None, "dev", path))
    return out


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def parse_pom(path: str, text: str) -> list[PackageDep]:
    root = ET.fromstring(text)
    out = []
    for dep in root.iter():
        if _strip_ns(dep.tag) != "dependency":
            continue
        fields = {_strip_ns(c.tag): (c.text or "").strip() for c in dep}
        if "artifactId" not in fields:
            continue
        name = f"{fields.get('groupId', '')}:{fields['artifactId']}".strip(":")
        scope = fields.get("scope") or "prod"
        out.append(PackageDep("maven", name, fields.get("version") or None, scope, path))
    return out


_GRADLE = re.compile(
    r"\b(implementation|api|compileOnly|runtimeOnly|testImplementation|testRuntimeOnly|kapt|annotationProcessor)"
    r"\s*\(?\s*['\"]([^:'\"]+):([^:'\"]+)(?::([^'\"]+))?['\"]"
)


def parse_gradle(path: str, text: str) -> list[PackageDep]:
    out = []
    for m in _GRADLE.finditer(text):
        conf = m.group(1)
        scope = "test" if conf.startswith("test") else "prod"
        out.append(PackageDep("maven", f"{m.group(2)}:{m.group(3)}", m.group(4), scope, path))
    return out


def parse_go_mod(path: str, text: str) -> list[PackageDep]:
    out = []
    in_block = False
    for raw in text.splitlines():
        line = raw.split("//")[0].strip()
        if line.startswith("require ("):
            in_block = True
            continue
        if in_block and line == ")":
            in_block = False
            continue
        if line.startswith("require "):
            line = line[len("require ") :]
        elif not in_block:
            continue
        parts = line.split()
        if len(parts) >= 2:
            scope = "indirect" if "indirect" in raw else "prod"
            out.append(PackageDep("go", parts[0], parts[1], scope, path))
    return out


def go_module_name(text: str) -> str | None:
    m = re.search(r"^module\s+(\S+)", text, flags=re.M)
    return m.group(1) if m else None


def parse_csproj(path: str, text: str) -> list[PackageDep]:
    root = ET.fromstring(text)
    out = []
    for el in root.iter():
        if _strip_ns(el.tag) == "PackageReference":
            name = el.get("Include") or el.get("Update")
            if name:
                ver = el.get("Version") or next(
                    ((c.text or "").strip() for c in el if _strip_ns(c.tag) == "Version"), None
                )
                out.append(PackageDep("nuget", name, ver, "prod", path))
    return out


def parse_cargo(path: str, text: str) -> list[PackageDep]:
    data = tomllib.loads(text)
    out = []
    for key, scope in (
        ("dependencies", "prod"),
        ("dev-dependencies", "dev"),
        ("build-dependencies", "build"),
    ):
        for name, spec in (data.get(key) or {}).items():
            ver = spec if isinstance(spec, str) else (spec.get("version") if isinstance(spec, dict) else None)
            out.append(PackageDep("cargo", name, ver, scope, path))
    return out


def _parser_for(path: str) -> Callable[[str, str], list[PackageDep]] | None:
    name = PurePosixPath(path).name
    if name == "package.json":
        return parse_package_json
    if name == "pyproject.toml":
        return parse_pyproject
    if re.fullmatch(r"requirements([-_.\w]*)\.txt", name) or (
        name.endswith(".txt") and "requirements" in path
    ):
        return parse_requirements
    if name == "pom.xml":
        return parse_pom
    if name in ("build.gradle", "build.gradle.kts"):
        return parse_gradle
    if name == "go.mod":
        return parse_go_mod
    if name.endswith(".csproj"):
        return parse_csproj
    if name == "Cargo.toml":
        return parse_cargo
    return None


def is_manifest(path: str) -> bool:
    return _parser_for(path) is not None


def parse_manifest(path: str, text: str) -> list[PackageDep]:
    parser = _parser_for(path)
    if parser is None:
        return []
    try:
        return parser(path, text)
    except Exception:  # noqa: BLE001 - malformed manifests must not break ingestion
        return []
