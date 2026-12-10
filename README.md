# vagrant-boxes

Vagrant boxes for Ubuntu and Debian with Docker pre-installed, mirrored from HCP Vagrant Registry and distributed via **GitHub Releases** (`.box` binaries + `SHA256SUMS.txt`) and **GitHub Pages** (Vagrant catalog JSON with `Content-Type: application/json`).

- **Catalog Index**: https://chaifeng.github.io/vagrant-boxes/
- **Releases**: https://github.com/chaifeng/vagrant-boxes/releases

## Usage

### In `Vagrantfile` (Recommended — supports multi-provider & amd64/arm64 auto-selection)

```ruby
Vagrant.configure("2") do |config|
  config.vm.box = "chaifeng/ubuntu-24.04-docker-27.3.1"
  config.vm.box_url = "https://chaifeng.github.io/vagrant-boxes/#{config.vm.box}.json"
end
```

For `chaifeng/*` boxes, a shorter alias is also served on GitHub Pages:

```ruby
config.vm.box_url = "https://chaifeng.github.io/vagrant-boxes/ubuntu-24.04-docker-27.3.1.json"
```

### Via Vagrant CLI

```bash
vagrant box add "https://chaifeng.github.io/vagrant-boxes/chaifeng/ubuntu-24.04-docker-27.3.1.json"
```

### Direct `.box` Download

Each GitHub Release tag matches the OS + Docker combination (e.g. `ubuntu-24.04-docker-27.3.1`) and contains `.box` files for all supported providers and architectures (`virtualbox`, `parallels`, `vmware_desktop`, `vmware_fusion` across `amd64`/`arm64`), along with `SHA256SUMS.txt`.

## Mirroring Boxes with GitHub Actions

The **Sync Vagrant Boxes** workflow (`.github/workflows/sync-box.yml`) resolves the latest active artifacts for every `(provider, architecture)` directly from HCP Vagrant Registry (automatically merging legacy `*-arm64` sibling boxes and skipping 0-byte uploads), publishes them to a GitHub Release, and updates the GitHub Pages catalog.

### Sync a specific box by name

Run via GitHub Actions UI (**Actions → Sync Vagrant Boxes → Run workflow**) or `gh` CLI:

```bash
gh workflow run sync-box.yml -f boxes="chaifeng/ubuntu-24.04-docker-29.0.2"
```

Multiple boxes can be separated by spaces or commas:

```bash
gh workflow run sync-box.yml -f boxes="chaifeng/ubuntu-24.04-docker-27.3.1 chaifeng/ubuntu-24.04-docker-29.0.2"
```

### Sync all curated boxes in `boxes.txt`

Leave `boxes` empty when triggering the workflow:

```bash
gh workflow run sync-box.yml
```

Already-uploaded assets matching the expected size and checksum are skipped automatically unless `force=true` is passed.

### Rebuild GitHub Pages catalog only

```bash
gh workflow run publish-pages.yml
```

## Repository Layout

- `boxes.txt` — Curated default list of boxes to mirror.
- `scripts/resolve_box.py` — Resolves latest valid `(provider, arch)` artifacts from HCP Vagrant Registry API.
- `scripts/sync_box.py` — Downloads, verifies, hashes, and uploads `.box` assets + `SHA256SUMS.txt` + `<tag>.json` to GitHub Releases.
- `scripts/build_pages.py` — Generates the static GitHub Pages catalog (`<registry>/<box>.json`, `<box>.json`, `catalog.json`, `index.html`) from published Releases.
- `.github/workflows/sync-box.yml` — Main mirror & publish workflow.
- `.github/workflows/publish-pages.yml` — Standalone GitHub Pages rebuild workflow.
