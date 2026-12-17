"""Operate on the Python lock owned by a Bazel or standalone workspace."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib


def _tool_path(path, runfile):
    if runfile:
        from python.runfiles import runfiles

        path = runfiles.Create().Rlocation(runfile)
    if not path or not Path(path).is_file():
        raise ValueError(f"missing declared tool input: {path or runfile}")
    return Path(path).resolve()


def _parser():
    parser = argparse.ArgumentParser(description=__doc__)
    uv = parser.add_mutually_exclusive_group(required=True)
    uv.add_argument("--uv", help="Path to the pinned uv executable")
    uv.add_argument("--uv-runfile", help=argparse.SUPPRESS)
    version = parser.add_mutually_exclusive_group(required=True)
    version.add_argument("--uv-version-file", help="File containing the pinned uv version")
    version.add_argument("--uv-version-runfile", help=argparse.SUPPRESS)

    commands = parser.add_subparsers(dest="command", required=True)
    update = commands.add_parser("update", help="Update the selected root's uv.lock")
    update.add_argument("--upgrade-package", action="append", default=[])
    update.add_argument("--upgrade", action="store_true")
    commands.add_parser("check", help="Check the existing uv.lock")
    export = commands.add_parser("export", help="Read a selected scope from uv.lock")
    export.add_argument("--package", action="append", default=[])
    export.add_argument("--group", action="append", default=[])
    export.add_argument("--extra", action="append", default=[])
    export.add_argument(
        "--format",
        choices=["requirements.txt", "pylock.toml", "constraints"],
        default="requirements.txt",
    )
    for command in commands.choices.values():
        command.add_argument("--project-root", type=Path, help="Selected build root")
    return parser


def run(options):
    uv = _tool_path(options.uv, options.uv_runfile)
    version_file = _tool_path(options.uv_version_file, options.uv_version_runfile)
    expected_version = version_file.read_text().strip()
    version = subprocess.check_output([uv, "--version"], text=True).split()
    if not expected_version or version[:2] != ["uv", expected_version]:
        raise ValueError(f"expected uv {expected_version}; got {' '.join(version)}")

    root = options.project_root or os.environ.get("BUILD_WORKSPACE_DIRECTORY")
    if root is None:
        raise ValueError("specify --project-root or use bazel run")
    root = Path(root).resolve()
    lock = root / "uv.lock"
    if lock.is_symlink():
        raise ValueError(f"uv.lock must belong to the selected root: {root}")
    manifest = root / "pyproject.toml"
    if manifest.is_file():
        project = tomllib.loads(manifest.read_text())
        if "workspace" in project.get("tool", {}).get("uv", {}):
            base = _workspace_command(uv, root)
            original = lock.read_bytes() if lock.is_file() or options.command != "update" else None
            locked = tomllib.loads(original.decode()) if original is not None else {}
            strategy = locked.get("options", {}).get("fork-strategy")
            if options.command == "update":
                return _run_staged(uv, root, lock, original, options, fork_strategy=strategy)
            _check_single_versions(locked)
            return _run_uv(base, options, fork_strategy=strategy)
        return _run_uv(_workspace_command(uv, root), options)

    if not lock.is_file():
        raise ValueError(f"bootstrap {lock} from the selected component manifests before using a root without pyproject.toml")
    original = lock.read_bytes()
    locked = tomllib.loads(original.decode())
    if options.command != "update":
        _check_single_versions(locked)
    return _run_staged(
        uv, root, lock, original, options,
        manifest=_workspace_manifest(lock, locked),
        fork_strategy=locked.get("options", {}).get("fork-strategy"),
    )


def _check_single_versions(locked):
    versions_by_name = {}
    for package in locked.get("package", []):
        version = package.get("version")
        if version is not None:
            name = re.sub(r"[-_.]+", "-", package["name"]).lower()
            versions_by_name.setdefault(name, set()).add(version)

    conflicts = [
        f"{name} ({', '.join(sorted(versions))})"
        for name, versions in sorted(versions_by_name.items())
        if len(versions) > 1
    ]
    if conflicts:
        raise ValueError("multiple versions in workspace uv.lock: " + "; ".join(conflicts))


def _workspace_manifest(lock, locked):
    members = locked.get("manifest", {}).get("members", [])
    paths_by_name = {}
    for package in locked.get("package", []):
        source = package.get("source", {})
        path = source.get("editable", source.get("virtual"))
        if path:
            paths_by_name[package["name"]] = path

    member_paths = [Path(paths_by_name.get(name, ".")) for name in members]
    if not member_paths or any(path == Path(".") or path.is_absolute() or ".." in path.parts for path in member_paths):
        raise ValueError(f"{lock} must record workspace members below the selected root")

    patterns = json.dumps(sorted(path.as_posix() for path in member_paths))
    return f"[tool.uv.workspace]\nmembers = {patterns}\n"


def _run_staged(uv, root, lock, original, options, manifest=None, fork_strategy=None):
    # Stage manifest-backed updates beside the checkout to retain relative
    # references to sibling projects. Reconstructed workspaces use member
    # paths inside the checkout.
    parent = root.parent if manifest is None else None
    try:
        temporary_directory = tempfile.TemporaryDirectory(prefix=".sonic-uv-", dir=parent)
    except PermissionError:
        temporary_directory = tempfile.TemporaryDirectory(prefix=".sonic-uv-")
    with temporary_directory as temporary:
        stage = Path(temporary)
        for entry in root.iterdir():
            if entry != lock and (manifest is None or entry.name != "pyproject.toml"):
                (stage / entry.name).symlink_to(entry, target_is_directory=entry.is_dir())
        if manifest is not None:
            (stage / "pyproject.toml").write_text(manifest)
        staged_lock = stage / "uv.lock"
        if original is not None:
            staged_lock.write_bytes(original)
        if options.command == "update" and original is None:
            fork_strategy = "fewest"
        result = _run_uv(_workspace_command(uv, stage), options, fork_strategy=fork_strategy)
        if result == 0 and options.command == "update":
            updated = staged_lock.read_bytes()
            _check_single_versions(tomllib.loads(updated.decode()))
            if updated != original:
                _replace_lock(lock, original, updated, staged_lock.stat().st_mode)
        return result


def _replace_lock(lock, original, updated, mode):
    # The resolver worked in a private directory. Serialize publication and
    # reject a staged update based on a lock another invocation has changed.
    directory = os.open(lock.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        current = lock.read_bytes() if lock.exists() else None
        if lock.is_symlink() or current != original:
            raise ValueError(f"{lock} changed during the update; rerun lock_update")
        with tempfile.NamedTemporaryFile(dir=lock.parent, prefix=".uv-lock-", delete=False) as output:
            pending = Path(output.name)
            try:
                output.write(updated)
                output.close()
                if current is not None:
                    mode = lock.stat().st_mode
                pending.chmod(mode & 0o777)
                pending.replace(lock)
            finally:
                pending.unlink(missing_ok=True)
    finally:
        os.close(directory)


def _workspace_command(uv, root):
    base = [uv, "--project", root, "--directory", root]
    discovered = Path(subprocess.check_output(base + ["workspace", "dir"], text=True).strip()).resolve()
    if discovered != root:
        raise ValueError(f"selected root {root} is part of uv workspace {discovered}")
    return base


def _run_uv(base, options, fork_strategy=None):
    if options.command == "update":
        args = ["lock"]
        if options.upgrade:
            args.append("--upgrade")
        for package in options.upgrade_package:
            args.append(f"--upgrade-package={package}")
    elif options.command == "check":
        args = ["lock", "--check"]
    else:
        output_format = "requirements.txt" if options.format == "constraints" else options.format
        args = [
            "export",
            "--locked",
            f"--format={output_format}",
            "--no-default-groups",
            "--no-emit-workspace",
            "--no-header",
            "--no-annotate",
        ]
        if options.format == "constraints":
            args.append("--no-hashes")
        for flag, values in (("package", options.package), ("group", options.group), ("extra", options.extra)):
            args.extend(f"--{flag}={value}" for value in values)
    if fork_strategy:
        args.append(f"--fork-strategy={fork_strategy}")
    return subprocess.run(base + args).returncode


def main():
    try:
        return run(_parser().parse_args())
    except subprocess.CalledProcessError as error:
        return error.returncode
    except (OSError, ValueError) as error:
        print(f"workspace lock: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
