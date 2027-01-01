"""Prepare and bind WebDAV WASI release assets to the checked source."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

TARGET = "wasm32-wasip2"
NOTICE = Path("release/webdav-wasi-notices.zip")
EXPECTED_NOTICE_SHA256 = "f28e66a1be6ce38d56bfa93442a60beb86c1a0b5569feeaff0e7d830dc9ae034"
RUSTC_RELEASE = "1.98.1"
RUSTC_COMMIT = "48a229ceaefd4985c50990b14116b6d856af0985"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def digest(path):
    return sha256(path.read_bytes())


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def verify_notices(lock, license_text, notice=NOTICE):
    require(digest(notice) == EXPECTED_NOTICE_SHA256, "Notice archive hash changed")
    with zipfile.ZipFile(notice) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)), "Duplicate notice entries")
        require(archive.testzip() is None, "Corrupt notice archive")
        entries = {}
        for line in archive.read("SHA256SUMS").decode().splitlines():
            expected, name = line.split("  ", 1)
            require(name not in entries, f"Duplicate notice checksum: {name}")
            entries[name] = expected
        require(set(entries) == set(names) - {"SHA256SUMS"}, "Incomplete notice checksums")
        for name, expected in entries.items():
            require(sha256(archive.read(name)) == expected, f"Notice checksum mismatch: {name}")
        require(archive.read("LICENSE") == license_text, "Project license changed")
        manifest = json.loads(archive.read("manifest.json"))
    require(manifest["lockfile_sha256"] == sha256(lock), "Cargo.lock changed; update notices")
    require(manifest["target"] == TARGET, "Notice target mismatch")
    require(manifest["rustc_release"] == RUSTC_RELEASE, "Notice Rust version mismatch")
    require(manifest["toolchain"]["rust_commit"] == RUSTC_COMMIT, "Notice compiler mismatch")
    return manifest


def prepare():
    source = run("git", "rev-parse", "HEAD")
    require(not run("git", "status", "--porcelain", "--untracked-files=no"), "Tracked source has changes")
    require(not os.environ.get("GITHUB_SHA") or os.environ["GITHUB_SHA"] == source,
            "Checked out source does not match workflow SHA")
    lock = Path("Cargo.lock").read_bytes()
    manifest = verify_notices(lock, Path("LICENSE").read_bytes())
    compiler = run("rustc", "-Vv")
    require(f"release: {RUSTC_RELEASE}" in compiler.splitlines(), "Unexpected rustc release")
    require(f"commit-hash: {RUSTC_COMMIT}" in compiler.splitlines(), "Unexpected rustc commit")
    metadata = json.loads(run("cargo", "metadata", "--locked", "--filter-platform",
                              TARGET, "--format-version", "1"))
    root = next(p for p in metadata["packages"] if p["id"] == metadata["resolve"]["root"])
    require(root["name"] == "webdav-wasi" and root["version"] == manifest["package_version"],
            "Release package does not match notice manifest")
    ref = os.environ.get("GITHUB_REF", "")
    if ref.startswith("refs/tags/"):
        require(ref == f"refs/tags/v{root['version']}", "Tag does not match Cargo package version")

    # The target-filtered Cargo resolution is evidence, not an exact linked-binary SBOM.
    # Omit paths and absolute local package IDs from the published asset.
    by_id = {p["id"]: p for p in metadata["packages"]}
    packages = sorted(
        ({"name": by_id[node["id"]]["name"], "version": by_id[node["id"]]["version"],
          "source": by_id[node["id"]]["source"], "license": by_id[node["id"]]["license"],
          "features": sorted(node["features"])}
         for node in metadata["resolve"]["nodes"]),
        key=lambda p: (p["name"], p["version"], p["source"] or ""),
    )
    wasm = Path("target") / TARGET / "release/webdav-wasi.wasm"
    require(wasm.read_bytes()[:8] == b"\x00asm\x0d\x00\x01\x00", "Expected a WASM component")
    shutil.copyfile(wasm, "webdav-wasi.wasm")
    shutil.copyfile(NOTICE, "webdav-wasi-notices.zip")
    wasm_digest = digest(Path("webdav-wasi.wasm"))
    Path("webdav-wasi.wasm.sha256").write_text(f"{wasm_digest}  ./webdav-wasi.wasm\n")
    provenance = {
        "source_commit": source, "ref": ref, "package": root["name"], "version": root["version"],
        "target": TARGET, "rustc": compiler, "cargo": run("cargo", "--version"),
        "lockfile_sha256": sha256(lock), "wasm_sha256": wasm_digest,
        "notice_archive_sha256": EXPECTED_NOTICE_SHA256,
        "dependency_inventory_scope": "Cargo target-filtered resolution, not exact linked-binary SBOM",
        "packages": packages,
    }
    Path("webdav-wasi-provenance.json").write_text(json.dumps(provenance, indent=2) + "\n")
    assets = ["webdav-wasi.wasm", "webdav-wasi.wasm.sha256", "webdav-wasi-notices.zip",
              "webdav-wasi-provenance.json"]
    Path("webdav-wasi-release.sha256").write_text("".join(
        f"{digest(Path(name))}  {name}\n" for name in assets))


if __name__ == "__main__":
    prepare()
