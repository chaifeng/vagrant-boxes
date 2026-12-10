#!/usr/bin/env python3
"""Build static GitHub Pages catalog site from published GitHub Releases.

Downloads each release's '<tag>.json' Vagrant catalog asset, writes:
  - <output>/<registry>/<box>.json   (canonical, matches config.vm.box)
  - <output>/<box>.json              (short alias for default repo owner boxes)
  - <output>/catalog.json            (machine-readable index of all boxes)
  - <output>/index.html              (browsable web index with Vagrantfile snippets)
  - <output>/.nojekyll
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def natural_sort_key(text: str) -> tuple[tuple[int, str], ...]:
    parts = re.split(r"(\d+)", text)
    return tuple((int(p), "") if p.isdigit() else (-1, p) for p in parts if p)


def fetch_releases(repo: str) -> list[dict[str, Any]]:
    proc = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{repo}/releases?per_page=100"],
        check=True,
        text=True,
        capture_output=True,
    )
    # `gh api --paginate` concatenates JSON arrays across pages; decode sequentially.
    decoder = json.JSONDecoder()
    raw = proc.stdout.strip()
    pos = 0
    releases: list[dict[str, Any]] = []
    while pos < len(raw):
        while pos < len(raw) and raw[pos].isspace():
            pos += 1
        if pos >= len(raw):
            break
        obj, pos = decoder.raw_decode(raw, pos)
        if isinstance(obj, list):
            releases.extend(obj)
        else:
            releases.append(obj)
    return releases


def download_json(url: str) -> dict[str, Any]:
    headers = {"User-Agent": "vagrant-boxes-pages/1.0", "Accept": "application/json"}
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def render_index_html(entries: list[dict[str, Any]], repo: str, pages_base_url: str) -> str:
    pages_base = pages_base_url.rstrip("/")
    updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows: list[str] = []

    for entry in entries:
        box_name = entry["name"]
        tag = entry["tag"]
        version = entry["version"]
        canonical_url = f"{pages_base}/{box_name}.json"
        release_url = f"https://github.com/{repo}/releases/tag/{tag}"

        badges = []
        for p in entry["providers"]:
            label = f"{p['name']}/{p['architecture']}"
            badges.append(
                f'<a class="badge" href="{html.escape(p["url"])}" '
                f'title="SHA256: {html.escape(p.get("checksum", ""))}">{html.escape(label)}</a>'
            )

        rows.append(
            "<tr>"
            f'<td><strong><a href="{html.escape(release_url)}">{html.escape(box_name)}</a></strong>'
            f'<div class="desc">{html.escape(entry.get("short_description", ""))}</div></td>'
            f'<td><code>{html.escape(version)}</code></td>'
            f'<td class="badges">{" ".join(badges)}</td>'
            f'<td><a href="{html.escape(canonical_url)}"><code>{html.escape(box_name)}.json</code></a></td>'
            "</tr>"
        )

    sample_box = entries[0]["name"] if entries else "chaifeng/ubuntu-24.04-docker-29.0.2"
    table_body = "\n".join(rows) if rows else '<tr><td colspan="4">No boxes published yet.</td></tr>'

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Vagrant Boxes Catalog — {html.escape(repo)}</title>
  <style>
    :root {{
      color-scheme: light dark;
      --bg: #ffffff;
      --fg: #1f2328;
      --muted: #656d76;
      --border: #d0d7de;
      --card: #f6f8fa;
      --accent: #0969da;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0d1117;
        --fg: #e6edf3;
        --muted: #8b949e;
        --border: #30363d;
        --card: #161b22;
        --accent: #58a6ff;
      }}
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Helvetica, Arial, sans-serif;
      background: var(--bg);
      color: var(--fg);
      margin: 0 auto;
      max-width: 1120px;
      padding: 2rem 1.25rem 4rem;
      line-height: 1.5;
    }}
    a {{ color: var(--accent); text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    pre {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 1rem;
      overflow-x: auto;
    }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 0.9em; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      margin-top: 1.5rem;
      font-size: 0.95rem;
    }}
    th, td {{
      text-align: left;
      padding: 0.75rem 0.6rem;
      border-bottom: 1px solid var(--border);
      vertical-align: top;
    }}
    th {{ background: var(--card); }}
    .desc {{ color: var(--muted); font-size: 0.85em; margin-top: 0.2rem; }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 0.35rem; }}
    .badge {{
      display: inline-block;
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 999px;
      padding: 0.15rem 0.55rem;
      font-size: 0.82em;
      white-space: nowrap;
    }}
    .meta {{ color: var(--muted); font-size: 0.9rem; }}
  </style>
</head>
<body>
  <h1>Vagrant Boxes Catalog</h1>
  <p class="meta">
    Hosted via <a href="https://github.com/{html.escape(repo)}">{html.escape(repo)}</a>
    GitHub Releases &amp; GitHub Pages &middot; {len(entries)} box(es) &middot; Updated {html.escape(updated_at)}
  </p>

  <h2>Usage in <code>Vagrantfile</code></h2>
  <pre><code>Vagrant.configure("2") do |config|
  config.vm.box = "{html.escape(sample_box)}"
  config.vm.box_url = "{html.escape(pages_base)}/#{{config.vm.box}}.json"
end</code></pre>

  <h2>Published Boxes</h2>
  <table>
    <thead>
      <tr>
        <th>Box</th>
        <th>Version</th>
        <th>Providers / Architectures (Direct Download)</th>
        <th>Catalog Metadata</th>
      </tr>
    </thead>
    <tbody>
      {table_body}
    </tbody>
  </table>
</body>
</html>
"""


def build_pages(repo: str, output_dir: Path, pages_base_url: str) -> None:
    repo_owner = repo.split("/", 1)[0]
    output_dir.mkdir(parents=True, exist_ok=True)
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")

    releases = fetch_releases(repo)
    entries: list[dict[str, Any]] = []

    for rel in releases:
        if rel.get("draft"):
            continue
        tag = rel.get("tag_name") or ""
        expected_asset = f"{tag}.json"
        asset_obj = next((a for a in rel.get("assets", []) if a.get("name") == expected_asset), None)
        if asset_obj is None:
            continue

        dl_url = asset_obj.get("browser_download_url")
        if not dl_url:
            continue

        print(f"Loading catalog metadata for release '{tag}'...", flush=True)
        catalog = download_json(dl_url)
        box_name = catalog.get("name")
        versions = catalog.get("versions") or []
        if not box_name or not versions:
            print(f"Skipping invalid catalog in release '{tag}'", file=sys.stderr)
            continue

        # Write canonical path: <output>/<registry>/<box>.json
        canonical_path = output_dir / f"{box_name}.json"
        canonical_path.parent.mkdir(parents=True, exist_ok=True)
        serialized = json.dumps(catalog, indent=2) + "\n"
        canonical_path.write_text(serialized, encoding="utf-8")

        # Write short alias for default owner: <output>/<box>.json
        if "/" in box_name:
            reg, short_box = box_name.split("/", 1)
            if reg == repo_owner:
                (output_dir / f"{short_box}.json").write_text(serialized, encoding="utf-8")

        latest_ver = versions[0]
        entries.append(
            {
                "name": box_name,
                "tag": tag,
                "version": latest_ver.get("version", ""),
                "short_description": catalog.get("short_description") or catalog.get("description", ""),
                "catalog_url": f"{pages_base_url.rstrip('/')}/{box_name}.json",
                "providers": latest_ver.get("providers", []),
            }
        )

    entries.sort(key=lambda e: natural_sort_key(e["name"]))

    (output_dir / "catalog.json").write_text(
        json.dumps(
            {
                "repository": repo,
                "pages_base_url": pages_base_url.rstrip("/"),
                "boxes": entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    (output_dir / "index.html").write_text(
        render_index_html(entries, repo=repo, pages_base_url=pages_base_url),
        encoding="utf-8",
    )
    print(f"Built GitHub Pages catalog in {output_dir} with {len(entries)} box(es).", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Build GitHub Pages Vagrant catalog site.")
    parser.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY", "chaifeng/vagrant-boxes"),
        help="GitHub repo (owner/name).",
    )
    parser.add_argument("--output", type=Path, default=Path("_site"), help="Output directory.")
    parser.add_argument(
        "--pages-base-url",
        default=os.environ.get("PAGES_BASE_URL", "https://chaifeng.github.io/vagrant-boxes"),
    )
    args = parser.parse_args()

    build_pages(repo=args.repo, output_dir=args.output, pages_base_url=args.pages_base_url)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
