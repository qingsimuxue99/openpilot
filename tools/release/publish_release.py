#!/usr/bin/env python3
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION_FILE = Path("openpilot/sunnypilot/common/version.h")
CHANGELOG_FILE = Path("CHANGELOG.md")


class ReleaseError(RuntimeError):
  pass


def command_text(command: list[str]) -> str:
  return shlex.join(command)


def run(command: list[str], cwd: Path, *, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess[str]:
  try:
    result = subprocess.run(
      command,
      cwd=cwd,
      check=False,
      text=True,
      encoding="utf-8",
      errors="replace",
      capture_output=capture,
    )
  except OSError as e:
    raise ReleaseError(f"failed to run {command_text(command)}: {e}") from e

  if check and result.returncode != 0:
    stderr = result.stderr.strip() if result.stderr else ""
    stdout = result.stdout.strip() if result.stdout else ""
    details = stderr or stdout or f"exit code {result.returncode}"
    raise ReleaseError(f"{command_text(command)} failed: {details}")

  return result


def git(root: Path, *args: str, check: bool = True, capture: bool = True) -> subprocess.CompletedProcess[str]:
  return run(["git", *args], root, check=check, capture=capture)


def git_show_text(root: Path, commit: str, path: Path) -> str:
  result = git(root, "show", f"{commit}:{path.as_posix()}", check=False)
  if result.returncode != 0:
    raise ReleaseError(f"file not found in release target {commit}: {path}")
  return result.stdout


def read_version(root: Path, commit: str) -> str:
  version_text = git_show_text(root, commit, VERSION_FILE)
  match = re.search(r'^\s*#define\s+SUNNYPILOT_VERSION\s+"([^"]+)"\s*$', version_text, re.MULTILINE)
  if match is None:
    raise ReleaseError(f"unable to find SUNNYPILOT_VERSION in {VERSION_FILE} at {commit}")
  return match.group(1).strip()


def read_release_notes(root: Path, notes_file: Path | None, commit: str) -> str:
  if notes_file is not None:
    path = notes_file if notes_file.is_absolute() else root / notes_file
    if not path.is_file():
      raise ReleaseError(f"release notes file not found: {path}")
    notes = path.read_text(encoding="utf-8").strip()
    if not notes:
      raise ReleaseError(f"release notes file is empty: {path}")
    return notes

  changelog = git_show_text(root, commit, CHANGELOG_FILE)
  first_section = re.split(r"\n\n(?=(?:sunnypilot Version|openpilot |Version ))", changelog, maxsplit=1)[0].strip()
  if not first_section:
    raise ReleaseError(f"unable to read the latest release notes from {CHANGELOG_FILE} at {commit}")
  return first_section


def tracked_worktree_dirty(root: Path) -> bool:
  result = git(root, "status", "--porcelain", "--untracked-files=no")
  return bool(result.stdout.strip())


def resolve_commit(root: Path, target: str) -> str:
  result = git(root, "rev-parse", "--verify", f"{target}^{{commit}}", check=False)
  if result.returncode != 0:
    raise ReleaseError(f"release target does not resolve to a commit: {target}")
  return result.stdout.strip()


def current_branch(root: Path) -> str:
  result = git(root, "rev-parse", "--abbrev-ref", "HEAD")
  return result.stdout.strip()


def commit_date(root: Path, commit: str) -> str:
  return git(root, "show", "-s", "--format=%cI", commit).stdout.strip()


def detect_provider(root: Path, remote: str) -> str:
  result = git(root, "remote", "get-url", remote, check=False)
  if result.returncode != 0:
    raise ReleaseError(f"git remote not found: {remote}")

  remote_url = result.stdout.strip().lower()
  if "github.com" in remote_url or "github" in remote_url:
    return "github"
  if "gitlab" in remote_url or "jihulab" in remote_url:
    return "gitlab"
  raise ReleaseError(f"unable to detect release provider from {remote}: {result.stdout.strip()}")


def validate_tag(root: Path, tag: str) -> None:
  result = git(root, "check-ref-format", f"refs/tags/{tag}", check=False)
  if result.returncode != 0:
    raise ReleaseError(f"invalid git tag: {tag}")


def safe_name(value: str) -> str:
  return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "release"


def sha256_file(path: Path) -> str:
  digest = hashlib.sha256()
  with path.open("rb") as f:
    for chunk in iter(lambda: f.read(1024 * 1024), b""):
      digest.update(chunk)
  return digest.hexdigest()


def expand_assets(root: Path, patterns: list[str]) -> list[Path]:
  assets: list[Path] = []
  seen: set[Path] = set()

  for pattern in patterns:
    path_pattern = Path(pattern).expanduser()
    if not path_pattern.is_absolute():
      path_pattern = root / path_pattern

    matches = [Path(p) for p in glob.glob(str(path_pattern), recursive=True)]
    if not matches:
      raise ReleaseError(f"release asset not found: {pattern}")

    for match in matches:
      resolved = match.resolve()
      if not resolved.is_file():
        raise ReleaseError(f"release asset is not a file: {resolved}")
      if resolved not in seen:
        assets.append(resolved)
        seen.add(resolved)

  return assets


def ensure_unique_asset_names(assets: list[Path]) -> None:
  names: dict[str, Path] = {}
  for asset in assets:
    previous = names.get(asset.name)
    if previous is not None and previous != asset:
      raise ReleaseError(f"release assets have the same file name: {previous} and {asset}")
    names[asset.name] = asset


def local_tag_commit(root: Path, tag: str) -> str | None:
  result = git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}", check=False)
  if result.returncode != 0:
    return None
  return result.stdout.strip()


def create_local_tag(root: Path, tag: str, target: str, title: str) -> None:
  commit = resolve_commit(root, target)
  existing_commit = local_tag_commit(root, tag)
  if existing_commit is not None:
    if existing_commit != commit:
      raise ReleaseError(f"tag {tag} already points to {existing_commit}, not {commit}")
    print(f"tag already exists: {tag} -> {existing_commit}")
    return

  git(root, "tag", "-a", tag, commit, "-m", title, capture=False)
  print(f"created tag: {tag} -> {commit}")


def push_tag(root: Path, remote: str, tag: str) -> None:
  git(root, "push", remote, f"refs/tags/{tag}", capture=False)
  print(f"pushed tag: {tag} -> {remote}")


def prepare_release(root: Path, args: argparse.Namespace, version: str, tag: str, title: str,
                    commit: str, provider: str, notes: str, assets: list[Path]) -> tuple[Path, Path, Path, list[Path]]:
  output_dir = args.output_dir
  if output_dir is None:
    output_dir = root / "dist" / "release" / safe_name(tag)
  elif not output_dir.is_absolute():
    output_dir = root / output_dir

  output_dir.mkdir(parents=True, exist_ok=True)
  notes_path = output_dir / "release-notes.md"
  notes_path.write_text(notes.rstrip() + "\n", encoding="utf-8")

  release_assets = list(assets)
  if args.bundle:
    bundle_path = output_dir / f"openpilot-{safe_name(tag)}.tar.gz"
    if bundle_path.exists():
      bundle_path.unlink()
    archive_root = f"openpilot-{safe_name(tag)}/"
    git(root, "archive", "--format=tar.gz", f"--prefix={archive_root}", "-o", str(bundle_path), commit, capture=False)
    release_assets.append(bundle_path.resolve())
    print(f"created source archive: {bundle_path}")

  ensure_unique_asset_names(release_assets)

  asset_metadata = []
  checksum_lines = []
  for asset in release_assets:
    digest = sha256_file(asset)
    asset_metadata.append({
      "name": asset.name,
      "path": str(asset),
      "size": asset.stat().st_size,
      "sha256": digest,
    })
    checksum_lines.append(f"{digest}  {asset.name}")

  manifest = {
    "schema_version": 1,
    "version": version,
    "tag": tag,
    "title": title,
    "provider": provider,
    "branch": current_branch(root),
    "commit": commit,
    "commit_date": commit_date(root, commit),
    "created_at": datetime.now(timezone.utc).isoformat(),
    "worktree_dirty": tracked_worktree_dirty(root),
    "notes_file": str(notes_path),
    "assets": asset_metadata,
  }

  manifest_path = output_dir / "release-manifest.json"
  manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

  checksums_path = output_dir / "SHA256SUMS.txt"
  checksums_path.write_text("\n".join(checksum_lines) + ("\n" if checksum_lines else ""), encoding="utf-8")

  return output_dir, notes_path, manifest_path, release_assets


def require_cli(provider: str) -> str:
  command = "gh" if provider == "github" else "glab"
  executable = shutil.which(command)
  if executable is None:
    raise ReleaseError(f"{command} is required to publish a {provider} release")
  return executable


def publish_release(root: Path, provider: str, tag: str, title: str, notes_path: Path,
                    assets: list[Path], args: argparse.Namespace) -> None:
  if provider == "none":
    print("release provider is none; tag only")
    return

  executable = require_cli(provider)
  if provider == "github":
    command = [
      executable,
      "release", "create", tag,
      *[str(asset) for asset in assets],
      "--title", title,
      "--notes-file", str(notes_path),
      "--verify-tag",
    ]
    if args.draft:
      command.append("--draft")
    if args.prerelease:
      command.append("--prerelease")
    if args.latest:
      command.append("--latest")
  else:
    if args.draft or args.prerelease or args.latest:
      raise ReleaseError("--draft, --prerelease, and --latest are only supported for GitHub releases")
    command = [
      executable,
      "release", "create", tag,
      *[str(asset) for asset in assets],
      "--name", title,
      "--notes-file", str(notes_path),
    ]

  run(command, root, capture=False)
  print(f"published {provider} release: {tag}")


def build_parser() -> argparse.ArgumentParser:
  parser = argparse.ArgumentParser(
    description="Prepare and publish an openpilot release. Nothing is written or published without --prepare or --publish.",
  )
  parser.add_argument("--repo", type=Path, default=ROOT, help="repository root (default: script repository)")
  parser.add_argument("--target", default="HEAD", help="commit or branch to release (default: HEAD)")
  parser.add_argument("--tag", help="release tag (default: v<version>)")
  parser.add_argument("--title", help="release title (default: <version> release)")
  parser.add_argument("--notes-file", type=Path, help="release notes file (default: latest CHANGELOG.md section)")
  parser.add_argument("--output-dir", type=Path, help="directory for notes, manifest, checksums, and optional bundle")
  parser.add_argument("--asset", action="append", default=[], help="artifact to upload; can be repeated and supports globs")
  parser.add_argument("--bundle", action="store_true", help="create a git archive of the target commit as a release asset")
  parser.add_argument("--remote", default="origin", help="git remote used for provider detection and tag push (default: origin)")
  parser.add_argument("--provider", choices=("auto", "github", "gitlab", "none"), default="auto",
                      help="release provider (default: detect from the git remote)")
  parser.add_argument("--allow-dirty", action="store_true", help="allow tracked working tree changes")
  parser.add_argument("--no-push-tag", action="store_true", help="create the local tag but do not push it")
  parser.add_argument("--draft", action="store_true", help="create a GitHub draft release")
  parser.add_argument("--prerelease", action="store_true", help="mark a GitHub release as a prerelease")
  parser.add_argument("--latest", action="store_true", help="mark a GitHub release as latest")
  parser.add_argument("--prepare", action="store_true", help="write release notes, manifest, checksums, and optional bundle")
  parser.add_argument("--publish", action="store_true", help="prepare, create and push the tag, then publish the release")
  return parser


def main() -> int:
  parser = build_parser()
  args = parser.parse_args()

  root = args.repo.resolve()
  if not (root / ".git").exists() and git(root, "rev-parse", "--git-dir", check=False).returncode != 0:
    parser.error(f"not a git repository: {root}")

  target_commit = resolve_commit(root, args.target)
  version = read_version(root, target_commit)
  tag = args.tag or f"v{version}"
  title = args.title or f"{version} release"
  validate_tag(root, tag)

  provider = detect_provider(root, args.remote) if args.provider == "auto" else args.provider
  assets = expand_assets(root, args.asset)
  notes = read_release_notes(root, args.notes_file, target_commit)

  if provider != "github" and (args.draft or args.prerelease or args.latest):
    raise ReleaseError("--draft, --prerelease, and --latest are only supported for GitHub releases")

  dirty = tracked_worktree_dirty(root)
  if dirty and not args.allow_dirty:
    raise ReleaseError("tracked working tree changes exist; commit them or pass --allow-dirty")

  if args.publish and provider != "none":
    require_cli(provider)

  output_dir = args.output_dir
  if output_dir is None:
    output_dir = root / "dist" / "release" / safe_name(tag)
  elif not output_dir.is_absolute():
    output_dir = root / output_dir

  print(f"repository: {root}")
  print(f"version:    {version}")
  print(f"tag:        {tag}")
  print(f"title:      {title}")
  print(f"target:     {args.target} ({target_commit})")
  print(f"provider:   {provider}")
  print(f"output:     {output_dir}")
  print(f"assets:     {len(assets)}")

  if not args.prepare and not args.publish:
    print("\npreview only; use --prepare to write release files or --publish to create the tag and release")
    print(f"notes preview:\n{notes[:800]}")
    return 0

  output_dir, notes_path, manifest_path, release_assets = prepare_release(
    root, args, version, tag, title, target_commit, provider, notes, assets,
  )
  print(f"prepared release metadata: {manifest_path}")
  print(f"prepared release notes:    {notes_path}")

  if not args.publish:
    return 0

  create_local_tag(root, tag, target_commit, title)
  if args.no_push_tag:
    print("tag push skipped by --no-push-tag")
  else:
    push_tag(root, args.remote, tag)

  publish_release(root, provider, tag, title, notes_path, release_assets, args)
  return 0


if __name__ == "__main__":
  try:
    sys.exit(main())
  except ReleaseError as e:
    print(f"error: {e}", file=sys.stderr)
    sys.exit(1)
