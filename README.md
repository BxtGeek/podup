# podup

<p align="center">
  <img src="banner-terminal.svg" alt="podup" width="100%">
</p>

Check and update your Podman container images from the terminal.

`podup` compares the image each container is running against what the registry
currently has for the same tag. If something is outdated, it pulls the new image and
recreates the container. It is a single Python file with no third-party Python
dependencies, built for homelabs that run Podman (with or without compose).

```
 podup · update

 CONTAINER    IMAGE                          STATUS              NOTE
 ───────────────────────────────────────────────────────────────────────────
 caddy        caddy:2                        ✔ up to date
 homepage     localhost/lantern:latest       ◆ local build       use update --rebuild
 uptime-kuma  louislam/uptime-kuma:nightly3  ↑ update available  remote 3e95193752a1

 3 containers · 1 up to date · 1 updates · 1 local

 ▸ Will update: uptime-kuma
 ▸ Proceed? [y/N] y

 ▸ uptime-kuma
   ✔ Pulling louislam/uptime-kuma:nightly3 (3.2s)
   ✔ Recreating via compose (1.4s)

 ✔ 1 updated  uptime-kuma
```

## Features

- Compares the running image with the registry **without pulling** it
- Works with Docker Hub, GHCR, Quay and any registry `skopeo` can reach
- Handles **locally built images** (`localhost/...`) instead of failing on them
- Recreates containers managed by **podman-compose** or **systemd/Quadlet** units
- Detects containers still running an old image after a new one was pulled
- Parallel checks, colored output, spinners, and a summary
- Confirmation prompt by default; `--yes` for unattended use
- Optional cleanup: `--prune` removes dangling images, `--prune-unused` / `podup clean` removes every image no container uses

## How it works

```
podman ps ──► for each container ──► local image info ─┐
                                                       ├─► compare ─► status
                      skopeo inspect (registry digest) ─┘
                                                              │
                                  update/restart needed? ◄────┘
                                              │
                      podman pull ─► recreate (compose / systemd) ─► done
```

1. **List containers.** `podman ps --format json` gives each container's name, image
   reference, image ID and labels.
2. **Read the local image.** `podman image inspect <ref>` returns the image ID and its
   `RepoDigests` (the registry digests the local image was pulled as).
3. **Read the remote digest.** `skopeo inspect --no-tags --format '{{.Digest}}' docker://<ref>`
   fetches only the manifest digest from the registry. Nothing is downloaded.
4. **Decide the status:**

   | Condition | Status |
   |---|---|
   | Remote digest is not among the local digests | `update available` |
   | Local tag points to a newer image than the container is running | `restart needed` |
   | Remote digest matches and the container is on that image | `up to date` |
   | Image is under `localhost/` (built locally) | `local build` (or `restart needed` if rebuilt) |
   | Image is pinned with `@sha256:...` | `pinned` |

5. **Update.** For `update available`, `podup` runs `podman pull`. It then recreates the
   container using the method the container was created with:

   | Managed by | Detected via | Action |
   |---|---|---|
   | podman-compose | `com.docker.compose.*` labels | `podman-compose up -d --force-recreate <service>` in the project directory |
   | systemd / Quadlet | `PODMAN_SYSTEMD_UNIT` label | `systemctl [--user] restart <unit>` |
   | plain `podman run` | none | image is pulled; you are told to recreate it manually |

   Plain `podman run` containers cannot be recreated automatically because Podman does not
   keep enough information to rebuild the original command. Moving them to compose or
   Quadlet fixes this.

6. **Locally built images.** There is no registry to compare against. After you rebuild
   an image yourself, the next `podup check` shows `restart needed`. With `--rebuild`,
   `podup` runs `podman-compose build --pull <service>` for compose services before
   recreating them.

## Requirements

- Linux with [Podman](https://podman.io/)
- [skopeo](https://github.com/containers/skopeo)
- Python 3.8+
- Optional: [podman-compose](https://github.com/containers/podman-compose) (or `podman compose`)

```bash
# Rocky / RHEL / Fedora
sudo dnf install -y podman skopeo python3

# Debian / Ubuntu
sudo apt install -y podman skopeo python3
```

## Install

**Option 1: one-liner**

```bash
curl -fsSL https://raw.githubusercontent.com/<your-username>/podup/main/podup.py -o /tmp/podup
sudo install -m 755 /tmp/podup /usr/local/bin/podup
```

**Option 2: clone and run the installer**

```bash
git clone https://github.com/<your-username>/podup.git
cd podup
sudo ./install.sh                  # installs to /usr/local/bin/podup
# or: PREFIX=$HOME/.local ./install.sh   # no root needed
```

**Option 3: run in place**

```bash
python3 podup.py check
```

Uninstall with `sudo rm /usr/local/bin/podup`.

> **Rootful vs rootless:** Podman keeps separate container stores per user. Run `podup`
> as the same user that owns the containers (root for rootful, your own user for rootless).

## Usage

```bash
podup check                       # status of running containers
podup check -a                    # include stopped containers
podup check jellyfin kavita       # only these containers

podup update                      # update everything outdated (asks first)
podup update jellyfin             # update one container
podup update -y --prune           # no prompt, then remove dangling images
podup update --rebuild homepage   # rebuild a locally built compose image too
podup update -y --prune-unused    # update, then remove all images no container uses

podup clean --dry-run             # list images no container uses, remove nothing
podup clean                       # remove them (asks first)
podup clean --keep node --keep postgres   # but never touch names containing these
```

| Option | Applies to | Meaning |
|---|---|---|
| `-a`, `--all` | check, update | include stopped containers |
| `-y`, `--yes` | update | skip the confirmation prompt |
| `--rebuild` | update | also rebuild `localhost/` images defined in compose files |
| `--prune` | update | run `podman image prune -f` afterwards (dangling images only) |
| `--prune-unused` | update | afterwards, remove every image no container uses (asks first unless `--yes`) |
| `--keep TEXT` | update, clean | never remove images whose name contains `TEXT`; repeatable |
| `--dry-run` | clean | only list what would be removed |

Set `NO_COLOR=1` to disable colors. Colors and spinners also turn off automatically when
the output is piped or redirected.

### Cleaning up unused images

Each update leaves the previous image behind as an untagged (`<none>`) image. `--prune`
removes those. `podup clean` (or `update --prune-unused`) goes further and removes every
image that no container references, including stopped containers.

```
 ▸ Unused images
   <none> 336e01b17f5a                1.6 GB
   postgres:18.6                      464.0 MB
   ghcr.io/bewcloud/bewcloud:v4.24.0  415.0 MB

   3 image(s), up to 2.4 GB (shared layers may free less)
```

Things to know before using it:

- An image counts as "in use" only while a container exists for it. If you ran
  `podman-compose down`, that stack's containers are gone and its images become
  "unused". They are re-pulled on the next `up`, but use `--keep` to protect them.
- Base images used to build local images (for example `node:22-alpine`) are unused too.
  Removing them is harmless but means the next build re-downloads them.
- Images are removed with plain `podman rmi` (never `-f`). If an image has dependent
  child images, Podman refuses and `podup` reports it and moves on.
- Volumes are never touched, only images.
- Use `podup clean --dry-run` first to see the list.

### Run it on a schedule (optional)

Checking daily is low-risk. Add this to `crontab -e` and send the output wherever you like:

```cron
0 7 * * * /usr/local/bin/podup check > /var/log/podup.log 2>&1
```

Unattended `podup update -y` works too, but it will pull whatever the tag points to,
including breaking releases. Prefer pinned tags (`:1`, `:2.4`) for services you care about.

## Limitations

- **Tag-based only.** `podup` finds newer builds of the tag you run (`:latest`, `:2`). It
  will not move you from `:1` to `:2`. Bump the tag in your compose file for major upgrades.
- **Private registries** need credentials. Run `podman login <registry>`; `skopeo` reads
  the same auth file.
- **Docker Hub rate limits** apply to manifest lookups. Run `podman login docker.io` if you
  hit them.
- **Rollback.** The previous image stays on disk until you run `--prune`, so you can point
  the container back at it if an update breaks something.
- **Multi-arch images.** Digests are compared at the manifest-list level, which is what
  `podman pull` records. If `podup check` shows `update available` forever for one image,
  run `podman pull` manually and compare `podman image inspect` RepoDigests.

## Troubleshooting

| Message | Fix |
|---|---|
| `'skopeo' not found in PATH` | Install skopeo |
| `ERROR ... Error parsing image name` | Image is not resolvable on a registry; `localhost/` images are handled, so check the reference with `podman ps` |
| `not compose/systemd managed` | Container was started with `podman run`; recreate it manually or move it to compose |
| `ERROR ... unauthorized` | `podman login <registry>` as the same user running `podup` |
| Compose recreate runs in the wrong place | The container's `com.docker.compose.project.working_dir` label must still point to the project directory |

## License

[MIT](LICENSE)
