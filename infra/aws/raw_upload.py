# /// script
# requires-python = ">=3.11"
# dependencies = ["zstandard"]
# ///
"""Copy a folder of raw data to the private S3 bucket in packs of about 1 GB.

    uv run raw_upload.py <folder> <s3://bucket/name> <work folder> --profile archi [--dry-run]

Only reads the folder. Safe to stop and run again: a file already sent with the same size
and time is skipped, so the same command later sends only what is new. Each pack is read
back and compared with the files before it is sent, and S3 checks what it receives.
The list of what was sent is <work folder>/contents.jsonl and, per pack, contents/ in S3.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import time

import zstandard

PACK_BYTES = 1_000_000_000
STILL_WRITING_SECONDS = 3600


class Hashing:
    """A file whose SHA-256 is taken while tarfile reads it."""

    def __init__(self, file):
        self.file, self.sha = file, hashlib.sha256()

    def read(self, size=-1):
        block = self.file.read(size)
        self.sha.update(block)
        return block


def find_files(root, sent):
    """Files not sent yet, and how many were left out because they are secret or in use."""
    todo, left_out = [], 0
    newest = time.time() - STILL_WRITING_SECONDS
    for folder, folders, names in os.walk(root, onerror=lambda error: sys.exit(f"cannot read: {error}")):
        folders.sort()
        for name in sorted(names):
            path = os.path.join(folder, name)
            info = os.stat(path)
            relative = os.path.relpath(path, root).replace(os.sep, "/")
            if name.startswith(".env") or info.st_mtime > newest:
                left_out += 1
            elif sent.get(relative) != (info.st_size, info.st_mtime_ns):
                todo.append((relative, path, info.st_size, info.st_mtime_ns))
    return todo, left_out


def packs(files):
    pack, size = [], 0
    for file in files:
        if pack and size + file[2] > PACK_BYTES:
            yield pack
            pack, size = [], 0
        pack.append(file)
        size += file[2]
    if pack:
        yield pack


def write_pack(target, files):
    rows = []
    with open(target, "wb") as raw, zstandard.ZstdCompressor(level=3, threads=-1).stream_writer(raw) as out:
        with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for relative, path, size, mtime_ns in files:
                entry = tarfile.TarInfo(relative)
                entry.size, entry.mtime = size, mtime_ns // 1_000_000_000
                with open(path, "rb") as file:
                    reader = Hashing(file)
                    tar.addfile(entry, reader)
                rows.append({"path": relative, "size": size, "mtime_ns": mtime_ns, "sha256": reader.sha.hexdigest()})
    return rows


def check_pack(target, rows):
    with open(target, "rb") as raw, zstandard.ZstdDecompressor().stream_reader(raw) as plain:
        with tarfile.open(fileobj=plain, mode="r|") as tar:
            found = [(m.name, hashlib.file_digest(tar.extractfile(m), "sha256").hexdigest()) for m in tar]
    if found != [(row["path"], row["sha256"]) for row in rows]:
        sys.exit(f"{target} differs from the files; nothing of it was sent")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder")
    parser.add_argument("target")
    parser.add_argument("work")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--dry-run", action="store_true", help="only count")
    args = parser.parse_args()

    root = os.path.abspath(args.folder)
    if not os.path.isdir(root):
        sys.exit(f"no such folder: {root}")
    if os.path.commonpath([root, os.path.abspath(args.work)]) == root:
        sys.exit("the work folder must be outside the data folder")
    if os.name == "nt" and not root.startswith("\\\\"):
        root = "\\\\?\\" + root  # paths longer than 260 letters
    os.makedirs(args.work, exist_ok=True)
    contents = os.path.join(args.work, "contents.jsonl")

    sent = {}
    if os.path.exists(contents):
        with open(contents, encoding="utf-8") as lines:
            for row in map(json.loads, lines):
                sent[row["path"]] = (row["size"], row["mtime_ns"])
    todo, left_out = find_files(root, sent)
    total = sum(file[2] for file in todo)
    print(f"{len(todo)} files, {total / 1e9:.1f} GB to send; {len(sent)} sent before; "
          f"{left_out} left out (.env files, or changed in the last hour)", flush=True)
    if args.dry_run:
        return

    def upload(path, name):
        subprocess.run(["aws", "s3", "cp", path, f"{args.target.rstrip('/')}/{name}", "--profile", args.profile,
                        "--checksum-algorithm", "SHA256", "--only-show-errors"], check=True)

    done, started = 0, time.time()
    for number, files in enumerate(packs(todo), 1):
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{number:04d}"
        pack, listing = (os.path.join(args.work, name + end) for end in (".tar.zst", ".jsonl"))
        rows = write_pack(pack, files)
        check_pack(pack, rows)
        lines = "".join(json.dumps(row | {"pack": name}, ensure_ascii=False) + "\n" for row in rows)
        with open(listing, "w", encoding="utf-8") as file:
            file.write(lines)
        upload(pack, f"packs/{name}.tar.zst")
        upload(listing, f"contents/{name}.jsonl")
        with open(contents, "a", encoding="utf-8") as file:
            file.write(lines)
        os.remove(pack)
        os.remove(listing)
        done += sum(file[2] for file in files)
        left = (time.time() - started) * (total - done) / done / 60 if done else 0
        print(f"{name}: {done / 1e9:.1f} of {total / 1e9:.1f} GB, about {left:.0f} min left", flush=True)
    print("finished", flush=True)


if __name__ == "__main__":
    main()
