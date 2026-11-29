#!/usr/bin/env python3
"""podup - check and update Podman container images.

  podup check                    show which containers have newer images
  podup check -a                 include stopped containers
  podup update                   update everything outdated (asks first)
  podup update jellyfin kavita   update specific containers
  podup update --rebuild homepage   rebuild locally built images (compose) too
  podup update --yes --prune     no prompt, remove dangling images afterwards
  podup update --prune-unused    also remove every image no container uses
  podup clean --dry-run          list images no container uses (removes nothing)
  podup clean --keep node        remove unused images, except names containing "node"

Statuses:
  up to date        registry digest matches local image
  update available  registry has a newer image for this tag
  restart needed    newer image exists locally; container still runs old one
  local build       locally built image (localhost/...), no registry to check
  pinned            pinned by digest

Requires: podman, skopeo (dnf install skopeo). Optional: podman-compose.
Set NO_COLOR=1 to disable colors.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

UP, OUTDATED, RESTART, LOCAL, SKIP, ERROR = "UP", "UPDATE", "RESTART", "LOCAL", "SKIP", "ERROR"

# ---------------------------------------------------------------- styling
TTY = sys.stdout.isatty()
COLOR = TTY and "NO_COLOR" not in os.environ
UNI = (sys.stdout.encoding or "").lower().startswith("utf")


def _c(code):
    return (lambda s: f"\033[{code}m{s}\033[0m") if COLOR else (lambda s: s)


bold, dim = _c("1"), _c("2")
red, green, yellow, blue, magenta, cyan = (_c(n) for n in ("31", "32", "33", "34", "35", "36"))

OK, FAIL, ARROW = ("✔", "✘", "▸") if UNI else ("OK", "X", ">")
RULE = "─" if UNI else "-"
STYLE = {  # status -> (icon, label, colorizer)
    UP: ("✔" if UNI else "+", "up to date", green),
    OUTDATED: ("↑" if UNI else "^", "update available", yellow),
    RESTART: ("⟳" if UNI else "~", "restart needed", magenta),
    LOCAL: ("◆" if UNI else "*", "local build", blue),
    SKIP: ("–" if UNI else "-", "pinned", dim),
    ERROR: ("✘" if UNI else "x", "error", red),
}


class Spinner:
    frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if UNI else "|/-\\"

    def __init__(self, text, indent=3):
        self.text, self.indent = text, " " * indent
        self._stop, self._t = threading.Event(), None

    def _spin(self):
        i = 0
        while not self._stop.is_set():
            sys.stdout.write(f"\r{self.indent}{cyan(self.frames[i % len(self.frames)])} {self.text}")
            sys.stdout.flush()
            i += 1
            self._stop.wait(0.08)

    def __enter__(self):
        if TTY:
            self._t = threading.Thread(target=self._spin, daemon=True)
            self._t.start()
        return self

    def __exit__(self, *exc):
        if self._t:
            self._stop.set()
            self._t.join()
            sys.stdout.write("\r\033[K")
            sys.stdout.flush()


def step(label, fn):
    """Run fn with a spinner; print a result line. Returns (ok, result)."""
    t0 = time.time()
    try:
        with Spinner(label):
            out = fn()
        print(f"   {green(OK)} {label} {dim(f'({time.time() - t0:.1f}s)')}")
        return True, out
    except Exception as e:  # noqa: BLE001
        lines = str(e).strip().splitlines()
        print(f"   {red(FAIL)} {label} {dim('— ' + (lines[-1] if lines else 'failed')[:100])}")
        return False, None


def banner(sub):
    print(f"\n {bold(cyan('podup'))} {dim('·')} {dim(sub)}\n")


# ---------------------------------------------------------------- podman
def run(cmd, cwd=None):
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip() or f"{cmd[0]} failed")
    return p.stdout


def list_containers(include_all):
    cmd = ["podman", "ps", "--format", "json"]
    if include_all:
        cmd.insert(2, "-a")
    return json.loads(run(cmd) or "[]")


def is_local(ref):
    """Images built on this host live under localhost/ and have no registry."""
    return ref.split("/", 1)[0] == "localhost"


def local_image(ref):
    info = json.loads(run(["podman", "image", "inspect", ref]))[0]
    digests = {d.split("@", 1)[1] for d in (info.get("RepoDigests") or []) if "@" in d}
    return info["Id"], digests


def remote_digest(ref):
    out = run(["skopeo", "inspect", "--no-tags", "--format", "{{.Digest}}", f"docker://{ref}"])
    return out.strip()


def check_one(c):
    name = (c.get("Names") or [c["Id"][:12]])[0]
    ref = c.get("Image", "")
    res = {"name": name, "image": ref, "labels": c.get("Labels") or {}, "status": SKIP, "note": ""}
    if "@sha256:" in ref:
        res["note"] = "pinned by digest"
        return res
    try:
        tag_id, local_digests = local_image(ref)
        running_id = c.get("ImageID", "")
        stale = bool(running_id) and not (tag_id.startswith(running_id) or running_id.startswith(tag_id))
        if is_local(ref):
            if stale:
                res["status"], res["note"] = RESTART, "image was rebuilt; container on old one"
            else:
                res["status"], res["note"] = LOCAL, "use update --rebuild"
        else:
            remote = remote_digest(ref)
            if remote not in local_digests:
                res["status"], res["note"] = OUTDATED, f"remote {remote[7:19]}"
            elif stale:
                res["status"], res["note"] = RESTART, "newer image pulled; container on old one"
            else:
                res["status"] = UP
    except Exception as e:  # noqa: BLE001
        res["status"], res["note"] = ERROR, str(e).splitlines()[-1][:100]
    return res


def check(include_all, names=None):
    cs = list_containers(include_all)
    if names:
        cs = [c for c in cs if any(n in names for n in (c.get("Names") or []))]
    with Spinner(f"Checking {len(cs)} container(s)", indent=1):
        with ThreadPoolExecutor(max_workers=8) as ex:
            return sorted(ex.map(check_one, cs), key=lambda r: r["name"])


# ---------------------------------------------------------------- output
def short(ref):
    for p in ("docker.io/library/", "docker.io/"):
        if ref.startswith(p):
            return ref[len(p):]
    return ref


def print_table(results):
    if not results:
        print(dim(" No containers found.\n"))
        return
    rows = []
    for r in results:
        icon, label, col = STYLE[r["status"]]
        rows.append((r["name"], short(r["image"]), f"{icon} {label}", col, r["note"]))
    w1 = max(len(x[0]) for x in rows + [("CONTAINER",) * 5])
    w2 = max(len(x[1]) for x in rows + [("", "IMAGE")])
    w3 = max(len(x[2]) for x in rows + [("", "", "STATUS")])
    avail = shutil.get_terminal_size((110, 20)).columns - (w1 + w2 + w3 + 9)

    print(f" {bold('CONTAINER'.ljust(w1))}  {bold('IMAGE'.ljust(w2))}  {bold('STATUS'.ljust(w3))}  {bold('NOTE')}")
    wn = max([4] + [min(len(x[4]), max(avail, 4)) for x in rows])
    print(" " + dim(RULE * (w1 + w2 + w3 + 4 + wn)))
    for name, image, status, col, note in rows:
        if avail > 12 and len(note) > avail:
            note = note[: avail - 1] + "…"
        print(f" {bold(name.ljust(w1))}  {image.ljust(w2)}  {col(status.ljust(w3))}  {dim(note)}")

    counts = {k: sum(1 for r in results if r["status"] == k) for k in STYLE}
    parts = [bold(f"{len(results)} containers")]
    for k, word in ((UP, "up to date"), (OUTDATED, "updates"), (RESTART, "restart needed"),
                    (LOCAL, "local"), (ERROR, "errors")):
        if counts[k]:
            parts.append(STYLE[k][2](f"{counts[k]} {word}"))
    print("\n " + dim(" · ").join(parts) + "\n")


# ---------------------------------------------------------------- update
def compose_cmd(labels):
    workdir = labels.get("com.docker.compose.project.working_dir")
    cfg = labels.get("com.docker.compose.project.config_files")
    cmd = ["podman-compose"] if shutil.which("podman-compose") else ["podman", "compose"]
    if cfg:
        for f in cfg.split(","):
            cmd += ["-f", f if os.path.isabs(f) or not workdir else os.path.join(workdir, f)]
    cwd = workdir if workdir and os.path.isdir(workdir) else None
    return cmd, cwd


def plan_steps(r, rebuild):
    """Return [(label, callable)] needed to bring a container onto its new image."""
    labels = r["labels"]
    service = labels.get("com.docker.compose.service")
    unit = labels.get("PODMAN_SYSTEMD_UNIT")
    steps = []
    if r["status"] == OUTDATED:
        steps.append((f"Pulling {short(r['image'])}", lambda: run(["podman", "pull", "-q", r["image"]])))
    if service:
        base, cwd = compose_cmd(labels)
        if rebuild and r["status"] == LOCAL:
            steps.append(("Rebuilding image", lambda: run(base + ["build", "--pull", service], cwd=cwd)))
        steps.append(("Recreating via compose",
                      lambda: run(base + ["up", "-d", "--force-recreate", service], cwd=cwd)))
    elif unit:
        cmd = ["systemctl"] + ([] if os.geteuid() == 0 else ["--user"]) + ["restart", unit]
        steps.append((f"Restarting {unit}", lambda: run(cmd)))
    return steps


def prune_images():
    print(f" {cyan(ARROW)} {bold('Cleanup')}")
    ok, out = step("Pruning dangling images",
                   lambda: len([x for x in run(["podman", "image", "prune", "-f"]).splitlines() if x.strip()]))
    if ok:
        print(dim(f"     {out} image(s) removed"))


def human(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1000


def unused_images(keep):
    """Images that no container (running, stopped or buildah) references."""
    imgs = json.loads(run(["podman", "images", "--format", "json"]) or "[]")
    try:
        ps = run(["podman", "ps", "-a", "--external", "--format", "json"])
    except RuntimeError:
        ps = run(["podman", "ps", "-a", "--format", "json"])
    used = [c.get("ImageID", "") for c in json.loads(ps or "[]")]
    keep = [k.lower() for k in (keep or [])]
    out = []
    for img in imgs:
        iid = img.get("Id", "")
        if any(u and (iid.startswith(u) or u.startswith(iid)) for u in used):
            continue
        names = [n for n in (img.get("Names") or img.get("RepoTags") or []) if n]
        if any(k in n.lower() for k in keep for n in names):
            continue
        out.append({"id": iid, "names": names, "size": img.get("Size", 0)})
    # untagged (dangling) first so their parents can be removed afterwards
    return sorted(out, key=lambda i: (bool(i["names"]), -(i["size"] or 0)))


def clean_unused(keep, yes, dry_run):
    print(f" {cyan(ARROW)} {bold('Unused images')}")
    imgs = unused_images(keep)
    if not imgs:
        print(f"   {green(OK)} nothing to remove\n")
        return
    labels = [", ".join(short(n) for n in i["names"]) or f"<none> {i['id'][:12]}" for i in imgs]
    w = max(len(x) for x in labels)
    for label, i in zip(labels, imgs):
        print(f"   {label.ljust(w)}  {dim(human(i['size']))}")
    total = sum(i["size"] or 0 for i in imgs)
    print(dim(f"\n   {len(imgs)} image(s), up to {human(total)} (shared layers may free less)\n"))
    if dry_run:
        print(dim("   dry run - nothing removed\n"))
        return
    if not yes and input(f" {yellow(ARROW)} Remove these images? [y/N] ").strip().lower() != "y":
        print(dim("\n Aborted.\n"))
        return
    print()
    removed = 0
    for label, i in zip(labels, imgs):
        targets = i["names"] or [i["id"]]
        ok, _ = step(f"Removing {label}", lambda t=targets: [run(["podman", "rmi", x]) for x in t])
        removed += bool(ok)
    print(f"\n {green(OK)} {bold(f'removed {removed} of {len(imgs)} image(s)')}\n")


def cleanup(args):
    if args.prune_unused:
        clean_unused(args.keep, args.yes, False)
    elif args.prune:
        prune_images()


def clean(args):
    banner("clean")
    clean_unused(args.keep, args.yes, args.dry_run)


def update(args):
    banner("update")
    results = check(args.all, args.names or None)
    print_table(results)
    wanted = {OUTDATED, RESTART} | ({LOCAL} if args.rebuild else set())
    todo = [r for r in results if r["status"] in wanted]
    if not todo:
        print(f" {green(OK)} {bold('Everything is up to date.')}\n")
        if args.prune or args.prune_unused:
            cleanup(args)
            print()
        return
    names = ", ".join(bold(r["name"]) for r in todo)
    print(f" {yellow(ARROW)} Will update: {names}")
    if not args.yes and input(f" {yellow(ARROW)} Proceed? [y/N] ").strip().lower() != "y":
        print(dim("\n Aborted.\n"))
        return

    done, failed = [], []
    for r in todo:
        print(f"\n {cyan(ARROW)} {bold(r['name'])}")
        steps = plan_steps(r, args.rebuild)
        if not steps:
            print(f"   {yellow('!')} not compose/systemd managed - recreate it manually")
            failed.append(r["name"])
            continue
        ok = all_ok = True
        for label, fn in steps:
            ok, _ = step(label, fn)
            if not ok:
                all_ok = False
                break
        (done if all_ok else failed).append(r["name"])

    if args.prune or args.prune_unused:
        print()
        cleanup(args)

    print()
    if done:
        print(f" {green(OK)} {bold(str(len(done)) + ' updated')}  {dim(', '.join(done))}")
    if failed:
        print(f" {red(FAIL)} {bold(str(len(failed)) + ' need attention')}  {dim(', '.join(failed))}")
    print()


def main():
    for tool in ("podman", "skopeo"):
        if not shutil.which(tool):
            sys.exit(f"'{tool}' not found in PATH")
    ap = argparse.ArgumentParser(prog="podup", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    c = sub.add_parser("check", help="check for newer images")
    c.add_argument("-a", "--all", action="store_true", help="include stopped containers")
    c.add_argument("names", nargs="*")
    u = sub.add_parser("update", help="pull newer images and recreate containers")
    u.add_argument("-a", "--all", action="store_true")
    u.add_argument("-y", "--yes", action="store_true", help="skip confirmation")
    u.add_argument("--rebuild", action="store_true", help="also rebuild locally built compose images")
    u.add_argument("--prune", action="store_true", help="remove dangling images afterwards")
    u.add_argument("--prune-unused", action="store_true",
                   help="remove every image no container uses (asks first unless --yes)")
    u.add_argument("--keep", action="append", default=[], metavar="TEXT",
                   help="with --prune-unused: never remove images whose name contains TEXT (repeatable)")
    u.add_argument("names", nargs="*")
    k = sub.add_parser("clean", help="remove images no container uses")
    k.add_argument("-y", "--yes", action="store_true", help="skip confirmation")
    k.add_argument("--dry-run", action="store_true", help="only list what would be removed")
    k.add_argument("--keep", action="append", default=[], metavar="TEXT",
                   help="never remove images whose name contains TEXT (repeatable)")
    args = ap.parse_args()

    try:
        if args.cmd == "update":
            update(args)
        elif args.cmd == "clean":
            clean(args)
        else:
            banner("check")
            a = args if args.cmd == "check" else argparse.Namespace(all=False, names=[])
            print_table(check(a.all, a.names or None))
    except KeyboardInterrupt:
        print(dim("\n Interrupted.\n"))
        sys.exit(130)


if __name__ == "__main__":
    main()
