#!/usr/bin/env python3
"""data7z - Pack and verify Linux data directories with 7-Zip (LZMA2).

Merged into Wildfire 5 as wildfire/pack7z (Rick's order, Dec 31, 2026):
the fourth of the four programs in the one application. Code unchanged
from data7z by AARPOTECH; reached as `wildfire data7z pack|verify`.

Exit codes:
  0  Success
  1  Integrity / manifest verification failed
  2  Usage, path, or missing 7z/7zz binary error
"""

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CHUNK_SIZE = 1024 * 1024  # 1 MiB
MANIFEST_NAME = ".data7z-manifest.json"
DEFAULT_EXCLUDES = ("*.tmp", "*.swp", "*.lock", "__pycache__")


def find_7z() -> str:
    for candidate in ("7zz", "7z"):
        found = shutil.which(candidate)
        if found:
            return found
    raise RuntimeError("Neither '7zz' nor '7z' was found on PATH.")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def is_excluded(rel_posix: str, patterns: list[str]) -> bool:
    parts = rel_posix.split("/")
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat) or any(fnmatch.fnmatch(p, pat) for p in parts):
            return True
    return False


def build_manifest(source: Path, excludes: list[str]) -> tuple[dict, list[str]]:
    entries: list[dict] = []
    rel_paths: list[str] = []

    for root, dirs, files in os.walk(source, followlinks=False):
        dirs.sort()
        files.sort()
        root_path = Path(root)

        pruned_dirs = []
        for d in dirs:
            full_d = root_path / d
            rel_d = full_d.relative_to(source).as_posix()
            if is_excluded(rel_d, excludes):
                continue
            if full_d.is_symlink():
                st = full_d.lstat()
                entries.append({
                    "path": rel_d,
                    "kind": "symlink",
                    "target": os.readlink(full_d),
                    "mode": oct(st.st_mode & 0o7777),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                })
                rel_paths.append(rel_d)
            else:
                pruned_dirs.append(d)
        dirs[:] = pruned_dirs

        for f in files:
            full_f = root_path / f
            rel_f = full_f.relative_to(source).as_posix()
            if rel_f == MANIFEST_NAME or is_excluded(rel_f, excludes):
                continue
            st = full_f.lstat()
            if full_f.is_symlink():
                entries.append({
                    "path": rel_f,
                    "kind": "symlink",
                    "target": os.readlink(full_f),
                    "mode": oct(st.st_mode & 0o7777),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                })
                rel_paths.append(rel_f)
            elif full_f.is_file():
                entries.append({
                    "path": rel_f,
                    "kind": "file",
                    "size": st.st_size,
                    "mtime_ns": st.st_mtime_ns,
                    "mode": oct(st.st_mode & 0o7777),
                    "uid": st.st_uid,
                    "gid": st.st_gid,
                    "sha256": sha256_file(full_f),
                })
                rel_paths.append(rel_f)

    manifest = {
        "schema": "data7z/v1",
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_name": source.name,
        "entry_count": len(entries),
        "total_bytes": sum(e.get("size", 0) for e in entries),
        "entries": entries,
    }
    return manifest, rel_paths


def run_cmd(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )


def write_receipt(archive: Path, digest: str) -> Path:
    receipt = archive.with_name(f"{archive.name}.sha256")
    receipt.write_text(f"{digest}  {archive.name}\n", encoding="utf-8", newline="\n")
    return receipt


def cmd_pack(args: argparse.Namespace) -> int:
    bin_7z = find_7z()
    source = Path(args.source).resolve()
    if not source.is_dir():
        raise ValueError(f"Source directory does not exist: {source}")

    archive = Path(args.output).resolve()
    if archive.suffix != ".7z":
        archive = archive.with_name(f"{archive.name}.7z")
    archive.parent.mkdir(parents=True, exist_ok=True)
    if archive.exists():
        archive.unlink()

    excludes = list(DEFAULT_EXCLUDES) + list(args.exclude or [])
    manifest, rel_paths = build_manifest(source, excludes)

    with tempfile.TemporaryDirectory(prefix="data7z_") as tmp:
        tmp_path = Path(tmp)
        listfile = tmp_path / "files.txt"
        listfile.write_text("\n".join(rel_paths) + ("\n" if rel_paths else ""), encoding="utf-8")

        manifest_file = tmp_path / MANIFEST_NAME
        manifest_file.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )

        solid_flag = "-ms=on" if args.solid else "-ms=off"
        base_cmd = [
            bin_7z,
            "a",
            "-t7z",
            "-m0=lzma2",
            f"-mx={args.level}",
            f"-mmt={args.threads}",
            solid_flag,
            "-snl",
            "-scsUTF-8",
            "-spd",
            "-bb0",
            "-bd",
            str(archive),
        ]

        if rel_paths:
            res = run_cmd(base_cmd + [f"@{listfile}"], cwd=source)
            if res.returncode != 0:
                raise RuntimeError(f"7z pack failed:\n{res.stderr or res.stdout}")

        res_manifest = run_cmd(base_cmd + [MANIFEST_NAME], cwd=tmp_path)
        if res_manifest.returncode != 0:
            raise RuntimeError(f"7z manifest append failed:\n{res_manifest.stderr or res_manifest.stdout}")

    test_res = run_cmd([bin_7z, "t", "-bd", str(archive)])
    if test_res.returncode != 0:
        sys.stderr.write(f"Archive integrity test failed:\n{test_res.stderr or test_res.stdout}\n")
        return 1

    digest = sha256_file(archive)
    receipt = write_receipt(archive, digest)
    compressed_bytes = archive.stat().st_size
    raw_bytes = manifest["total_bytes"]
    ratio = (compressed_bytes / raw_bytes * 100.0) if raw_bytes else 0.0

    summary = {
        "status": "ok",
        "archive": str(archive),
        "receipt": str(receipt),
        "sha256": digest,
        "entries": manifest["entry_count"],
        "raw_bytes": raw_bytes,
        "compressed_bytes": compressed_bytes,
        "ratio_pct": round(ratio, 2),
        "level": args.level,
        "solid": args.solid,
    }
    print(json.dumps(summary, indent=2))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    bin_7z = find_7z()
    archive = Path(args.archive).resolve()
    if not archive.is_file():
        raise ValueError(f"Archive does not exist: {archive}")

    receipt = Path(args.receipt).resolve() if args.receipt else archive.with_name(f"{archive.name}.sha256")
    if receipt.is_file():
        fields = receipt.read_text(encoding="utf-8", errors="replace").strip().split()
        if not fields:
            print(json.dumps({"status": "fail", "reason": "bad_receipt", "receipt": str(receipt)}))
            return 1
        expected = fields[0]
        actual = sha256_file(archive)
        if actual != expected:
            print(json.dumps({"status": "fail", "reason": "receipt_mismatch", "expected": expected, "actual": actual}))
            return 1

    test_res = run_cmd([bin_7z, "t", "-bd", str(archive)])
    if test_res.returncode != 0:
        print(json.dumps({"status": "fail", "reason": "7z_test_failed", "detail": test_res.stderr or test_res.stdout}))
        return 1

    if args.deep:
        with tempfile.TemporaryDirectory(prefix="data7z_verify_") as tmp:
            tmp_path = Path(tmp)
            ext = run_cmd([bin_7z, "x", "-y", "-snl", "-bd", f"-o{tmp_path}", str(archive)])
            if ext.returncode != 0:
                print(json.dumps({"status": "fail", "reason": "extract_failed", "detail": ext.stderr or ext.stdout}))
                return 1
            manifest_path = tmp_path / MANIFEST_NAME
            if not manifest_path.is_file():
                print(json.dumps({"status": "fail", "reason": "missing_manifest"}))
                return 1
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                entries = manifest["entries"]
            except (ValueError, KeyError, TypeError):
                print(json.dumps({"status": "fail", "reason": "bad_manifest"}))
                return 1
            mismatches = []
            for entry in entries:
                target = tmp_path / entry["path"]
                if entry["kind"] == "file":
                    if not target.is_file() or sha256_file(target) != entry["sha256"]:
                        mismatches.append(entry["path"])
                elif entry["kind"] == "symlink":
                    if not target.is_symlink() or os.readlink(target) != entry["target"]:
                        mismatches.append(entry["path"])
            if mismatches:
                print(json.dumps({"status": "fail", "reason": "member_mismatch", "paths": mismatches}))
                return 1

    print(json.dumps({"status": "ok", "archive": str(archive), "deep": bool(args.deep)}))
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="7-Zip LZMA2 packaging tool for Linux data storage.")
    sub = parser.add_subparsers(dest="command", required=True)

    pack = sub.add_parser("pack", help="Compress a directory into a verified .7z archive.")
    pack.add_argument("source", help="Directory to compress.")
    pack.add_argument("-o", "--output", required=True, help="Output .7z archive path.")
    pack.add_argument("-l", "--level", type=int, choices=range(0, 10), default=5, help="LZMA2 compression level (0-9, default 5).")
    pack.add_argument("-t", "--threads", default="on", help="Thread count or 'on'/'off' (default 'on').")
    pack.add_argument("--no-solid", dest="solid", action="store_false", help="Disable solid blocks for faster single-file extraction.")
    pack.add_argument("-x", "--exclude", action="append", help="Extra glob pattern to exclude (repeatable).")
    pack.set_defaults(func=cmd_pack)

    verify = sub.add_parser("verify", help="Verify receipt, 7z CRC, and optional per-file SHA-256 manifest.")
    verify.add_argument("archive", help="Path to .7z archive.")
    verify.add_argument("-r", "--receipt", help="Optional path to .sha256 receipt file.")
    verify.add_argument("--deep", action="store_true", help="Extract to a temp dir and verify every member SHA-256.")
    verify.set_defaults(func=cmd_verify)

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv if argv is not None else sys.argv[1:])
        return args.func(args)
    except (ValueError, RuntimeError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
