#!/usr/bin/env python3
"""Resolve Vagrant boxes from HCP Vagrant Registry API (2022-09-30).

Given a box spec such as 'chaifeng/ubuntu-24.04-docker-27.3.1' (or bare
'ubuntu-24.04-docker-27.3.1'), queries the HCP Vagrant Registry for the base box
and any legacy '<box>-arm64' sibling box, then selects the latest ACTIVE
non-empty artifact for every (provider, architecture) pair.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HCP_API_BASE = "https://api.cloud.hashicorp.com/vagrant/2022-09-30"
VAGRANT_CLOUD_BASE = "https://vagrantcloud.com"
DEFAULT_REGISTRY = "chaifeng"
USER_AGENT = "vagrant-boxes-mirror/1.0"


def version_sort_key(version: str) -> tuple[tuple[int, str], ...]:
    """Compare dotted version strings numerically (e.g. 202407.22.10 > 202407.22.2)."""
    parts = version.split(".")
    key: list[tuple[int, str]] = []
    for part in parts:
        if part.isdigit():
            key.append((int(part), ""))
        else:
            m = re.match(r"^(\d+)(.*)$", part)
            if m:
                key.append((int(m.group(1)), m.group(2)))
            else:
                key.append((-1, part))
    return tuple(key)


def normalize_vagrant_version(version: str) -> str:
    """Ensure catalog version has at least X.Y.Z numeric parts for Vagrant."""
    if re.match(r"^\d+\.\d+\.\d+$", version):
        return version
    nums = re.findall(r"\d+", version)
    if not nums:
        return "0.0.1"
    while len(nums) < 3:
        nums.append("0")
    return ".".join(nums[:3])


def parse_box_spec(spec: str, default_registry: str = DEFAULT_REGISTRY) -> tuple[str, str]:
    """Parse '<registry>/<box>' or '<box>' into (registry, box_name)."""
    cleaned = spec.strip().strip("/")
    if not cleaned:
        raise ValueError("Empty box specification")
    if "/" in cleaned:
        parts = cleaned.split("/")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(f"Invalid box spec '{spec}'; expected '<registry>/<box>' or '<box>'")
        registry, box = parts
    else:
        registry, box = default_registry, cleaned

    for label, val in (("registry", registry), ("box", box)):
        if not re.match(r"^[A-Za-z0-9._-]+$", val):
            raise ValueError(f"Invalid {label} name '{val}' in '{spec}'")
    return registry, box


def release_tag_for(registry: str, box: str, default_registry: str = DEFAULT_REGISTRY) -> str:
    """Derive a clean GitHub Release tag for a box."""
    if registry == default_registry:
        return box
    return f"{registry}--{box}"


def fetch_hcp_box(registry: str, box: str, retries: int = 5) -> dict[str, Any] | None:
    """Fetch expanded box metadata from HCP Vagrant Registry. Returns None on 404."""
    url = (
        f"{HCP_API_BASE}/registry/{urllib.parse.quote(registry)}"
        f"/box/{urllib.parse.quote(box)}?expanded=true"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return data.get("box")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                delay = min(60, 2**attempt)
                print(
                    f"HTTP {exc.code} fetching {registry}/{box}, retrying in {delay}s "
                    f"(attempt {attempt}/{retries})...",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            body = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"HTTP {exc.code} fetching {url}: {body}") from exc
        except urllib.error.URLError as exc:
            if attempt < retries:
                delay = min(60, 2**attempt)
                print(
                    f"Network error fetching {registry}/{box}: {exc}, retrying in {delay}s...",
                    file=sys.stderr,
                )
                time.sleep(delay)
                continue
            raise RuntimeError(f"Failed fetching {url}: {exc}") from exc
    return None


def resolve_box(
    spec: str,
    default_registry: str = DEFAULT_REGISTRY,
    merge_arm64_sibling: bool = True,
) -> dict[str, Any]:
    """Resolve latest valid artifacts for all (provider, arch) combinations of a box."""
    registry, box = parse_box_spec(spec, default_registry=default_registry)

    # If the user explicitly passed a *-arm64 box, don't look for *-arm64-arm64.
    is_explicit_arm64 = box.endswith("-arm64")

    sources: list[tuple[str, bool, dict[str, Any]]] = []
    main_data = fetch_hcp_box(registry, box)
    if main_data is not None:
        sources.append((box, is_explicit_arm64, main_data))

    if merge_arm64_sibling and not is_explicit_arm64:
        arm_box = f"{box}-arm64"
        arm_data = fetch_hcp_box(registry, arm_box)
        if arm_data is not None:
            sources.append((arm_box, True, arm_data))

    if not sources:
        raise LookupError(f"Box '{registry}/{box}' not found on HCP Vagrant Registry")

    primary_meta = sources[0][2]
    short_description = (primary_meta.get("short_description") or "").strip()
    description = (primary_meta.get("description") or "").strip() or short_description
    if not description:
        description = f"Vagrant box {registry}/{box} mirrored from HCP Vagrant Registry"
    if not short_description:
        short_description = description

    tag = release_tag_for(registry, box, default_registry=default_registry)

    # Map (provider, arch) -> best artifact record
    best: dict[tuple[str, str], dict[str, Any]] = {}

    for source_box, is_arm_sibling, box_data in sources:
        for ver in box_data.get("versions", []):
            if ver.get("state") != "ACTIVE":
                continue
            ver_name = ver["name"]
            ver_key = version_sort_key(ver_name)

            for prov in ver.get("providers", []):
                prov_name = prov["name"]
                for arch_entry in prov.get("architectures", []):
                    bdata = arch_entry.get("box_data") or {}
                    size = int(bdata.get("size") or 0)
                    if size <= 0:
                        continue

                    raw_arch = arch_entry.get("architecture_type") or "unknown"
                    if raw_arch == "unknown":
                        arch = "arm64" if is_arm_sibling else "amd64"
                    else:
                        arch = raw_arch

                    download_url = (
                        f"{VAGRANT_CLOUD_BASE}/{urllib.parse.quote(registry)}/boxes/"
                        f"{urllib.parse.quote(source_box)}/versions/"
                        f"{urllib.parse.quote(ver_name)}/providers/"
                        f"{urllib.parse.quote(prov_name)}/"
                        f"{urllib.parse.quote(raw_arch)}/vagrant.box"
                    )

                    candidate = {
                        "source_box": f"{registry}/{source_box}",
                        "source_version": ver_name,
                        "provider": prov_name,
                        "arch": arch,
                        "raw_arch": raw_arch,
                        "size": size,
                        "download_url": download_url,
                        "asset_name": f"{tag}-{prov_name}-{arch}.box",
                        "_ver_key": ver_key,
                        "_is_arm_sibling": is_arm_sibling,
                    }

                    pa_key = (prov_name, arch)
                    existing = best.get(pa_key)
                    if existing is None:
                        best[pa_key] = candidate
                    elif ver_key > existing["_ver_key"]:
                        best[pa_key] = candidate
                    elif ver_key == existing["_ver_key"] and existing["_is_arm_sibling"] and not is_arm_sibling:
                        # Prefer main box over -arm64 sibling when version is identical
                        best[pa_key] = candidate

    if not best:
        raise LookupError(f"Box '{registry}/{box}' has no active downloadable artifacts")

    # Sort assets deterministically by (provider, arch)
    assets: list[dict[str, Any]] = []
    arches_by_provider: dict[str, set[str]] = {}
    for (prov_name, arch), item in sorted(best.items()):
        arches_by_provider.setdefault(prov_name, set()).add(arch)

    max_ver_item = max(best.values(), key=lambda x: x["_ver_key"])
    unified_version = normalize_vagrant_version(max_ver_item["source_version"])

    for (prov_name, arch), item in sorted(best.items()):
        prov_arches = arches_by_provider[prov_name]
        if len(prov_arches) == 1:
            is_default_arch = True
        else:
            is_default_arch = arch == "amd64" or ("amd64" not in prov_arches and arch == sorted(prov_arches)[0])

        clean_item = {k: v for k, v in item.items() if not k.startswith("_")}
        clean_item["default_architecture"] = is_default_arch
        assets.append(clean_item)

    return {
        "registry": registry,
        "box": box,
        "name": f"{registry}/{box}",
        "tag": tag,
        "version": unified_version,
        "description": description,
        "short_description": short_description,
        "source_boxes": [f"{registry}/{src_box}" for src_box, _, _ in sources],
        "assets": assets,
    }


def parse_box_list(raw_input: str, boxes_file: Path, default_registry: str = DEFAULT_REGISTRY) -> list[str]:
    """Parse box specs from CLI/workflow input, falling back to boxes.txt when empty."""
    tokens: list[str] = []
    if raw_input.strip():
        for token in re.split(r"[\s,]+", raw_input.strip()):
            if token:
                tokens.append(token)
    else:
        for line in boxes_file.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                tokens.append(line)

    normalized: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        registry, box = parse_box_spec(token, default_registry=default_registry)
        full = f"{registry}/{box}"
        if full not in seen:
            seen.add(full)
            normalized.append(full)
    return normalized


def main() -> int:
    parser = argparse.ArgumentParser(description="Resolve Vagrant boxes from HCP Vagrant Registry.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_resolve = sub.add_parser("resolve", help="Resolve a single box to JSON.")
    p_resolve.add_argument("box", help="Box spec, e.g. chaifeng/ubuntu-24.04-docker-27.3.1")
    p_resolve.add_argument("--default-registry", default=DEFAULT_REGISTRY)
    p_resolve.add_argument("--no-merge-arm64", action="store_true")

    p_matrix = sub.add_parser("matrix", help="Output normalized JSON list of boxes for Actions matrix.")
    p_matrix.add_argument("--boxes", default="", help="Comma/space/newline separated box names.")
    p_matrix.add_argument("--boxes-file", type=Path, default=Path("boxes.txt"))
    p_matrix.add_argument("--default-registry", default=DEFAULT_REGISTRY)

    args = parser.parse_args()

    if args.command == "resolve":
        result = resolve_box(
            args.box,
            default_registry=args.default_registry,
            merge_arm64_sibling=not args.no_merge_arm64,
        )
        print(json.dumps(result, indent=2))
        return 0

    if args.command == "matrix":
        boxes = parse_box_list(args.boxes, args.boxes_file, default_registry=args.default_registry)
        if not boxes:
            print("No boxes selected.", file=sys.stderr)
            return 1
        print(json.dumps(boxes))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
