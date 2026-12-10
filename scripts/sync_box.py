#!/usr/bin/env python3
"""Download a Vagrant box (all latest providers/architectures) from HCP Vagrant
Registry and publish it as a GitHub Release with SHA256SUMS.txt and a Vagrant
catalog JSON file.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

from resolve_box import DEFAULT_REGISTRY, resolve_box

MAX_GITHUB_ASSET_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB GitHub Release asset limit


def run_cmd(cmd: list[str], capture: bool = True, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        check=check,
        text=True,
        capture_output=capture,
    )


def format_size(num_bytes: int) -> str:
    mib = num_bytes / (1024 * 1024)
    if mib >= 1024:
        return f"{mib / 1024:.2f} GiB"
    return f"{mib:.1f} MiB"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(8 * 1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def get_existing_release(repo: str, tag: str) -> dict[str, Any] | None:
    """Return existing release info via GitHub API, or None if not found."""
    proc = run_cmd(
        ["gh", "api", f"repos/{repo}/releases/tags/{urllib.parse.quote(tag, safe='')}"],
        check=False,
    )
    if proc.returncode != 0:
        if "404" in proc.stderr or "Not Found" in proc.stdout or "Not Found" in proc.stderr:
            return None
        raise RuntimeError(f"Failed querying release '{tag}': {proc.stderr.strip()}")
    return json.loads(proc.stdout)


def download_release_text_asset(repo: str, tag: str, asset_name: str, workdir: Path) -> str | None:
    out_path = workdir / f"existing-{asset_name}"
    if out_path.exists():
        out_path.unlink()
    proc = run_cmd(
        [
            "gh",
            "release",
            "download",
            tag,
            "--repo",
            repo,
            "--pattern",
            asset_name,
            "--output",
            str(out_path),
        ],
        check=False,
    )
    if proc.returncode != 0 or not out_path.exists():
        return None
    content = out_path.read_text(encoding="utf-8", errors="replace")
    out_path.unlink(missing_ok=True)
    return content


def load_existing_checksums(
    repo: str,
    tag: str,
    release_info: dict[str, Any],
    workdir: Path,
) -> dict[str, str]:
    """Collect known SHA256 checksums for existing release assets."""
    checksums: dict[str, str] = {}

    # 1. GitHub REST API asset `digest` field (format: "sha256:<hex>") if present
    for asset in release_info.get("assets", []):
        digest = asset.get("digest") or ""
        m = re.match(r"^sha256:([0-9a-fA-F]{64})$", digest)
        if m:
            checksums[asset["name"]] = m.group(1).lower()

    asset_names = {a["name"] for a in release_info.get("assets", [])}

    # 2. Existing SHA256SUMS.txt
    if "SHA256SUMS.txt" in asset_names:
        text = download_release_text_asset(repo, tag, "SHA256SUMS.txt", workdir)
        if text:
            for line in text.splitlines():
                m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+)$", line.strip())
                if m:
                    checksums.setdefault(m.group(2).strip(), m.group(1).lower())

    # 3. Existing catalog <tag>.json
    catalog_asset = f"{tag}.json"
    if catalog_asset in asset_names:
        text = download_release_text_asset(repo, tag, catalog_asset, workdir)
        if text:
            try:
                catalog = json.loads(text)
                for ver in catalog.get("versions", []):
                    for prov in ver.get("providers", []):
                        if prov.get("checksum_type") == "sha256" and prov.get("checksum") and prov.get("url"):
                            fname = urllib.parse.unquote(prov["url"].rsplit("/", 1)[-1])
                            checksums.setdefault(fname, prov["checksum"].lower())
            except json.JSONDecodeError:
                pass

    return checksums


def download_box_file(url: str, dest: Path, expected_size: int, retries: int = 5) -> None:
    """Download a .box file with retries and validate its size."""
    for attempt in range(1, retries + 1):
        dest.unlink(missing_ok=True)
        print(f"Downloading {url} -> {dest.name} (attempt {attempt}/{retries})...", flush=True)
        proc = subprocess.run(
            [
                "curl",
                "-fSL",
                "--retry",
                "3",
                "--retry-delay",
                "5",
                "--retry-all-errors",
                "--connect-timeout",
                "30",
                "--max-time",
                "1800",
                "-A",
                "Vagrant/2.4.3",
                "-o",
                str(dest),
                url,
            ],
            check=False,
        )
        if proc.returncode == 0 and dest.exists():
            actual_size = dest.stat().st_size
            if actual_size == 0:
                print("Downloaded file is empty, retrying...", file=sys.stderr)
            elif expected_size > 0 and actual_size != expected_size:
                print(
                    f"Size mismatch for {dest.name}: got {actual_size}, expected {expected_size}, retrying...",
                    file=sys.stderr,
                )
            else:
                # Quick sanity check: avoid accidentally uploading an HTML/JSON error page
                with dest.open("rb") as f:
                    head = f.read(64).lstrip()
                if head.startswith((b"<!DOCTYPE", b"<html", b"<HTML", b'{"code":', b'{"errors":')):
                    print(f"Downloaded content looks like an error page: {head[:60]!r}", file=sys.stderr)
                else:
                    return
        if attempt < retries:
            delay = min(120, 10 * attempt)
            print(f"Download failed (exit {proc.returncode}), sleeping {delay}s before retry...", file=sys.stderr)
            time.sleep(delay)

    raise RuntimeError(f"Failed to download valid box from {url} after {retries} attempts")


def ensure_release(repo: str, tag: str, title: str, notes_file: Path) -> None:
    if get_existing_release(repo, tag) is not None:
        return
    print(f"Creating GitHub Release '{tag}' in {repo}...", flush=True)
    run_cmd(
        [
            "gh",
            "release",
            "create",
            tag,
            "--repo",
            repo,
            "--title",
            title,
            "--notes-file",
            str(notes_file),
        ],
        capture=False,
    )


def upload_asset(repo: str, tag: str, path: Path, retries: int = 3) -> None:
    for attempt in range(1, retries + 1):
        print(f"Uploading {path.name} to release '{tag}' (attempt {attempt}/{retries})...", flush=True)
        proc = run_cmd(
            ["gh", "release", "upload", tag, str(path), "--repo", repo, "--clobber"],
            capture=False,
            check=False,
        )
        if proc.returncode == 0:
            return
        if attempt < retries:
            delay = 10 * attempt
            print(f"Upload failed (exit {proc.returncode}), retrying in {delay}s...", file=sys.stderr)
            time.sleep(delay)
    raise RuntimeError(f"Failed uploading {path.name} to release '{tag}'")


def build_catalog_json(
    resolved: dict[str, Any],
    repo: str,
    checksums: dict[str, str],
) -> dict[str, Any]:
    tag = resolved["tag"]
    providers_out: list[dict[str, Any]] = []
    for asset in resolved["assets"]:
        asset_name = asset["asset_name"]
        url = (
            f"https://github.com/{repo}/releases/download/"
            f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(asset_name, safe='')}"
        )
        providers_out.append(
            {
                "name": asset["provider"],
                "architecture": asset["arch"],
                "default_architecture": asset["default_architecture"],
                "checksum_type": "sha256",
                "checksum": checksums[asset_name],
                "url": url,
            }
        )

    return {
        "name": resolved["name"],
        "description": resolved["description"],
        "short_description": resolved["short_description"],
        "versions": [
            {
                "version": resolved["version"],
                "status": "active",
                "providers": providers_out,
            }
        ],
    }


def build_release_notes(
    resolved: dict[str, Any],
    repo: str,
    pages_base_url: str,
    checksums: dict[str, str],
    actual_sizes: dict[str, int],
) -> str:
    tag = resolved["tag"]
    box_name = resolved["name"]
    pages_base = pages_base_url.rstrip("/")
    catalog_url = f"{pages_base}/{box_name}.json"

    lines = [
        f"Mirrored Vagrant box **`{box_name}`** (catalog version `{resolved['version']}`).",
        "",
        f"> {resolved['short_description']}",
        "",
        "### Usage in `Vagrantfile`",
        "",
        "```ruby",
        'Vagrant.configure("2") do |config|',
        f'  config.vm.box = "{box_name}"',
        f'  config.vm.box_url = "{catalog_url}"',
        "end",
        "```",
        "",
        "Or add directly via CLI:",
        "",
        "```bash",
        f'vagrant box add "{catalog_url}"',
        "```",
        "",
        "### Included Providers & Architectures",
        "",
        "| Provider | Arch | Default | Size | Source Box & Version | SHA256 |",
        "| --- | --- | :---: | ---: | --- | --- |",
    ]

    for asset in resolved["assets"]:
        aname = asset["asset_name"]
        sha = checksums.get(aname, "pending")
        short_sha = f"`{sha[:12]}...`" if len(sha) == 64 else sha
        sz = actual_sizes.get(aname, asset["size"])
        default_mark = "yes" if asset["default_architecture"] else "no"
        dl_url = (
            f"https://github.com/{repo}/releases/download/"
            f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(aname, safe='')}"
        )
        lines.append(
            f"| [{asset['provider']}]({dl_url}) | `{asset['arch']}` | {default_mark} | "
            f"{format_size(sz)} | `{asset['source_box']}` (`{asset['source_version']}`) | {short_sha} |"
        )

    skipped_oversized = resolved.get("skipped_oversized") or []
    if skipped_oversized:
        skipped_desc = ", ".join(
            f"`{a['provider']}/{a['arch']}` ({format_size(a['size'])})" for a in skipped_oversized
        )
        lines.extend(
            [
                "",
                f"> Note: Skipped oversized provider asset(s) exceeding GitHub Releases' 2 GiB limit: {skipped_desc}.",
            ]
        )

    lines.extend(
        [
            "",
            "Full checksums are available in `SHA256SUMS.txt` and Vagrant catalog metadata in "
            f"`{tag}.json` (published to GitHub Pages with `Content-Type: application/json`).",
        ]
    )
    return "\n".join(lines) + "\n"


def sync_box(
    box_spec: str,
    repo: str,
    pages_base_url: str,
    default_registry: str = DEFAULT_REGISTRY,
    providers_filter: set[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> None:
    resolved = resolve_box(box_spec, default_registry=default_registry)
    tag = resolved["tag"]

    if providers_filter:
        resolved["assets"] = [a for a in resolved["assets"] if a["provider"] in providers_filter]
        if not resolved["assets"]:
            raise LookupError(
                f"Box '{resolved['name']}' has no assets matching providers: {sorted(providers_filter)}"
            )

    # Filter out individual assets that exceed GitHub Releases' 2 GiB single-file limit
    skipped_oversized: list[dict[str, Any]] = []
    valid_assets: list[dict[str, Any]] = []
    for asset in resolved["assets"]:
        if asset["size"] >= MAX_GITHUB_ASSET_BYTES:
            skipped_oversized.append(asset)
        else:
            valid_assets.append(asset)

    if skipped_oversized:
        for asset in skipped_oversized:
            print(
                f"WARNING: Skipping {asset['asset_name']} ({format_size(asset['size'])}) — "
                "exceeds GitHub Releases 2 GiB single-file limit.",
                file=sys.stderr,
                flush=True,
            )

    if not valid_assets:
        raise RuntimeError(
            f"Box '{resolved['name']}' has no assets under GitHub Releases 2 GiB single-file limit."
        )

    # Recompute default_architecture per remaining provider in case an arch was filtered out
    arches_by_provider: dict[str, set[str]] = {}
    for asset in valid_assets:
        arches_by_provider.setdefault(asset["provider"], set()).add(asset["arch"])
    for asset in valid_assets:
        prov_arches = arches_by_provider[asset["provider"]]
        if len(prov_arches) == 1:
            asset["default_architecture"] = True
        else:
            asset["default_architecture"] = (
                asset["arch"] == "amd64"
                or ("amd64" not in prov_arches and asset["arch"] == sorted(prov_arches)[0])
            )

    resolved["assets"] = valid_assets
    resolved["skipped_oversized"] = skipped_oversized

    print(
        f"Resolved {resolved['name']} -> tag={tag}, version={resolved['version']}, "
        f"{len(resolved['assets'])} asset(s):",
        flush=True,
    )
    for asset in resolved["assets"]:
        print(
            f"  - {asset['asset_name']} ({format_size(asset['size'])}) "
            f"from {asset['source_box']}@{asset['source_version']} [{asset['provider']}/{asset['raw_arch']}]",
            flush=True,
        )

    if dry_run:
        print("Dry-run mode enabled; skipping download and upload.")
        return

    with tempfile.TemporaryDirectory(prefix="vagrant-sync-") as tmp:
        workdir = Path(tmp)
        existing_release = get_existing_release(repo, tag)
        existing_assets: dict[str, dict[str, Any]] = {}
        existing_checksums: dict[str, str] = {}

        if existing_release is not None:
            for a in existing_release.get("assets", []):
                existing_assets[a["name"]] = a
            if not force:
                existing_checksums = load_existing_checksums(repo, tag, existing_release, workdir)
        else:
            init_notes = workdir / "init-notes.md"
            init_notes.write_text(
                f"Syncing Vagrant box `{resolved['name']}` (in progress)...\n",
                encoding="utf-8",
            )
            ensure_release(repo, tag, resolved["name"], init_notes)

        checksums: dict[str, str] = {}
        actual_sizes: dict[str, int] = {}

        for asset in resolved["assets"]:
            aname = asset["asset_name"]
            expected_size = asset["size"]
            existing = existing_assets.get(aname)

            if (
                not force
                and existing is not None
                and (expected_size == 0 or int(existing.get("size", -1)) == expected_size)
                and aname in existing_checksums
            ):
                print(
                    f"Skipping {aname}: already uploaded ({format_size(int(existing['size']))}, "
                    f"sha256={existing_checksums[aname][:12]}...).",
                    flush=True,
                )
                checksums[aname] = existing_checksums[aname]
                actual_sizes[aname] = int(existing["size"])
                continue

            dest = workdir / aname
            try:
                download_box_file(asset["download_url"], dest, expected_size=expected_size)
                actual_sizes[aname] = dest.stat().st_size
                digest = sha256_file(dest)
                checksums[aname] = digest
                print(
                    f"Verified {aname}: {format_size(actual_sizes[aname])}, sha256={digest}",
                    flush=True,
                )
                upload_asset(repo, tag, dest)
            finally:
                # Immediately free runner disk space before fetching the next box
                dest.unlink(missing_ok=True)

        # Write & upload SHA256SUMS.txt
        sums_path = workdir / "SHA256SUMS.txt"
        sums_lines = [f"{checksums[a['asset_name']]}  {a['asset_name']}" for a in resolved["assets"]]
        sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
        upload_asset(repo, tag, sums_path)

        # Write & upload Vagrant catalog JSON (<tag>.json)
        catalog = build_catalog_json(resolved, repo=repo, checksums=checksums)
        catalog_path = workdir / f"{tag}.json"
        catalog_path.write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
        upload_asset(repo, tag, catalog_path)

        # Update Release notes
        notes_path = workdir / "release-notes.md"
        notes_path.write_text(
            build_release_notes(
                resolved=resolved,
                repo=repo,
                pages_base_url=pages_base_url,
                checksums=checksums,
                actual_sizes=actual_sizes,
            ),
            encoding="utf-8",
        )
        run_cmd(
            [
                "gh",
                "release",
                "edit",
                tag,
                "--repo",
                repo,
                "--title",
                resolved["name"],
                "--notes-file",
                str(notes_path),
            ],
            capture=False,
        )
        print(f"Successfully synced release '{tag}' ({resolved['name']}).", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Mirror a Vagrant box to GitHub Releases.")
    parser.add_argument("--box", required=True, help="Box spec, e.g. chaifeng/ubuntu-24.04-docker-27.3.1")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "chaifeng/vagrant-boxes"),
        help="Target GitHub repo (owner/name).",
    )
    parser.add_argument(
        "--pages-base-url",
        default=os.environ.get("PAGES_BASE_URL", "https://chaifeng.github.io/vagrant-boxes"),
        help="GitHub Pages base URL serving catalog JSON files.",
    )
    parser.add_argument("--default-registry", default=DEFAULT_REGISTRY)
    parser.add_argument(
        "--providers",
        default="",
        help="Optional comma/space-separated provider filter (e.g. parallels,virtualbox,vmware_desktop).",
    )
    parser.add_argument("--force", action="store_true", help="Re-download and overwrite existing assets.")
    parser.add_argument("--dry-run", action="store_true", help="Resolve only without downloading/uploading.")
    args = parser.parse_args()

    providers_filter = {p for p in re.split(r"[\s,]+", args.providers.strip()) if p} or None

    sync_box(
        box_spec=args.box,
        repo=args.repo,
        pages_base_url=args.pages_base_url,
        default_registry=args.default_registry,
        providers_filter=providers_filter,
        force=args.force,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
