"""Build the ready-made "Maine Ocean Accounts" collection that ships in the lab release, already indexed, so a new
user can ask about the database the moment the models are downloaded.

    .venv/bin/python tools/build_ocean_pack.py ../maine-ocean-accounts-db build/pack
        [--reuse collections/maine-test/index.sqlite]

It copies the DuckDB database, the 87 dataset cards and the guides from the maine-ocean-accounts-db repository into
<out>/Maine Ocean Accounts/files/, then indexes them with embeddinggemma (Ollama must be running). --reuse takes the
vectors of identical passages from an index you already built, which saves most of the ten minutes of embedding.

The result holds NOEP (E16) tables, so it goes only into the private lab release, never into a public download.
"""
import argparse
import datetime as dt
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

NAME = "Maine Ocean Accounts"
GUIDES = {"README.md": "About the Maine ocean accounts database.md", "EXCLUDED.md": "What is left out and why.md",
          "docs/CONNECTIONS.md": "How the sources connect.md", "docs/DATASETS.md": "Dataset list.md"}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path, help="the maine-ocean-accounts-db folder")
    ap.add_argument("out", type=Path, help="folder to write the collection into (made if missing)")
    ap.add_argument("--reuse", type=Path, help="an index.sqlite whose vectors may be reused for identical passages")
    args = ap.parse_args()
    repo, out = args.repo.resolve(), args.out.resolve()
    if not (repo / "db" / "ocean_accounts.duckdb").exists():
        sys.exit(f"{repo} does not look like the maine-ocean-accounts-db repository.")
    os.environ["LOCALRAG_HOME"] = str(out)  # before importing localrag, so collections are made in out/
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from localrag import collection as coll
    from localrag.models import Models, document_text

    root = out / NAME
    if root.exists():
        shutil.rmtree(root)
    c = coll.Collection.create(NAME)
    files = c.files_dir
    (files / "cards").mkdir(parents=True)
    shutil.copy2(repo / "db" / "ocean_accounts.duckdb", files / "ocean_accounts.duckdb")
    for card in sorted((repo / "catalog" / "cards").glob("*.md")):
        shutil.copy2(card, files / "cards" / card.name)
    for src, dest in GUIDES.items():
        shutil.copy2(repo / src, files / dest)
    # Zip files keep times to the second, so whole seconds here mean nothing looks changed after unzipping.
    for p in files.rglob("*"):
        if p.is_file():
            t = int(p.stat().st_mtime)
            os.utime(p, (t, t))

    if args.reuse:
        model = c.settings["embed_model"]
        con = sqlite3.connect(args.reuse)
        known = {document_text(model, text, Path(title).stem): vec
                 for title, text, vec in con.execute("SELECT title, text, vec FROM chunks")}
        con.close()
        real = Models.embed
        hits = [0, 0]

        def embed(self, m, texts):
            missing = [t for t in texts if t not in known]
            fresh = dict(zip(missing, real(self, m, missing))) if missing else {}
            hits[0] += len(texts) - len(missing)
            hits[1] += len(missing)
            import numpy as np
            return [np.frombuffer(known[t], np.float32).tolist() if t in known else fresh[t] for t in texts]

        Models.embed = embed

    def progress(message, done, total):
        print(f"\r{message[:110]:<110}", end="", flush=True)

    report = c.update(progress)
    print()
    if args.reuse:
        print(f"Reused {hits[0]} vectors, embedded {hits[1]} passages.")
    if report["errors"]:
        sys.exit("Problems: " + "; ".join(report["errors"]))
    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True,
                            text=True).stdout.strip()
    s = c.status()
    (root / "pack.json").write_text(json.dumps({
        "name": NAME, "source": "maine-ocean-accounts-db", "commit": commit,
        "built": dt.date.today().isoformat(), "files": len(s["files"]), "passages": s["chunks"],
        "tables": s["tables"], "note": "Holds NOEP (E16) tables: share only inside the lab.",
        "local_only": True}, indent=2))  # so the app never sends its passages to an online service
    con = sqlite3.connect(c.index_path)  # fold the write-ahead log into the index so it ships as one file
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    for leftover in ("index.sqlite-wal", "index.sqlite-shm", ".lock"):
        (root / leftover).unlink(missing_ok=True)
    print(f"{root}: {len(s['files'])} files, {s['chunks']:,} passages, {s['tables']} tables, {s['pending']} pending")


if __name__ == "__main__":
    main()
