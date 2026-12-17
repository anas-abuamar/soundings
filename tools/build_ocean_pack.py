"""Build the two ready-made collections of the Blue Economy edition, already indexed, so a new user can ask about the
Maine data the moment the models are downloaded.

    .venv/bin/python tools/build_ocean_pack.py ../maine-ocean-accounts-db build/pack [--reuse <index.sqlite> ...]

The maine-ocean-accounts-db repository holds one database. The app gets it as two collections:
- "Maine Blue Economy": the curated ocean accounts (E, V, P, T, X datasets) and the Gulf of Maine water data
  (V28, W01, W02), with their cards and the guides. New chats start here, and the starter questions ask it.
- "Maine data library": the 247 series of the Maine data library (G01-G17), with their cards.
The library's 34,000 series have descriptive names that a small model's SQL and Connect's series search would pick
over the curated ones (a lobster question would land on a library file), so they live in their own database file.
Ask both at once with + in the app.

Each collection gets its DuckDB file, cards and guides in <out>/<name>/files/, indexed with embeddinggemma (Ollama
must be running). --reuse takes the vectors of identical passages from indexes you already built, which saves most
of the embedding time.

Everything in it is public (December 2026): NOEP (E16), Maine DMR and DaRTS data are republished with permission.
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

NAME = "Maine Blue Economy"
LIBRARY = "Maine data library"
GUIDES = {"README.md": "About the Maine Blue Economy database.md", "EXCLUDED.md": "What is left out and why.md",
          "docs/CONNECTIONS.md": "How the sources connect.md", "docs/DATASETS.md": "Dataset list.md"}
LIBRARY_GUIDES = {"library/README.md": "About the Maine data library.md"}
IS_LIBRARY = "dataset_id LIKE 'G%'"
STORAGE = "v1.5.0"  # the file format DuckDB 1.5 and newer read (the data download says DuckDB 1.5.6 or newer)
NOTE = "Public data: NOEP (E16), Maine DMR and DaRTS republished with permission; cite the original sources."


def split_database(src, main_db, library_db):
    """The main database without the library's series, and a database of the library alone (same tables)."""
    import duckdb

    shutil.copy2(src, main_db)
    c = duckdb.connect(str(main_db))
    c.execute(f"DELETE FROM observations WHERE series_id IN (SELECT series_id FROM series WHERE {IS_LIBRARY})")
    c.execute(f"DELETE FROM series WHERE {IS_LIBRARY}")
    c.execute(f"DELETE FROM datasets WHERE {IS_LIBRARY}")
    c.execute("DELETE FROM source_files WHERE path LIKE 'library/%'")
    c.execute("CHECKPOINT")
    c.close()
    _compact(main_db)

    library_db.unlink(missing_ok=True)
    c = duckdb.connect()
    c.execute(f"ATTACH '{library_db}' AS lib (STORAGE_VERSION '{STORAGE}')")
    c.execute("USE lib")
    c.execute(f"ATTACH '{src}' AS src (READ_ONLY)")
    c.execute(f"CREATE TABLE datasets AS SELECT * FROM src.datasets WHERE {IS_LIBRARY} ORDER BY dataset_id")
    c.execute(f"CREATE TABLE series AS SELECT * FROM src.series WHERE {IS_LIBRARY} ORDER BY series_id")
    c.execute("CREATE TABLE observations AS SELECT o.* FROM src.observations o JOIN series s USING (series_id) "
              "ORDER BY o.series_id, o.period")
    c.execute("CREATE TABLE flag_legend AS SELECT * FROM src.flag_legend WHERE flag IN "
              "(SELECT DISTINCT flag FROM observations) ORDER BY flag")
    c.execute("CREATE TABLE source_files AS SELECT * FROM src.source_files WHERE path LIKE 'library/%' ORDER BY path")
    view = c.execute("SELECT sql FROM duckdb_views() WHERE database_name = 'src' AND view_name = 'series_coverage'"
                     ).fetchone()
    if view:
        c.execute(view[0].replace("src.", ""))
    c.execute("USE memory")
    c.execute("DETACH src")
    c.execute("DETACH lib")
    c.close()


def _compact(path):
    """Rewrite a DuckDB file so the deleted rows' space is given back (DuckDB does not shrink files in place)."""
    import duckdb

    tmp = path.with_suffix(".compact.duckdb")
    tmp.unlink(missing_ok=True)
    c = duckdb.connect()
    c.execute(f"ATTACH '{tmp}' AS dst (STORAGE_VERSION '{STORAGE}')")
    c.execute(f"ATTACH '{path}' AS src (READ_ONLY)")
    c.execute("COPY FROM DATABASE src TO dst")
    c.execute("DETACH src")
    c.execute("DETACH dst")
    c.close()
    tmp.replace(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("repo", type=Path, help="the maine-ocean-accounts-db folder")
    ap.add_argument("out", type=Path, help="folder to write the collections into (made if missing)")
    ap.add_argument("--reuse", type=Path, nargs="*", default=[],
                    help="index.sqlite files whose vectors may be reused for identical passages")
    args = ap.parse_args()
    repo, out = args.repo.resolve(), args.out.resolve()
    if not (repo / "db" / "ocean_accounts.duckdb").exists():
        sys.exit(f"{repo} does not look like the maine-ocean-accounts-db repository.")
    os.environ["LOCALRAG_HOME"] = str(out)  # before importing localrag, so collections are made in out/
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from localrag import collection as coll
    from localrag.models import Models, document_text

    if args.reuse:  # vectors of passages already embedded, by the passage text the model sees
        known, real, hits = {}, Models.embed, [0, 0]
        for index in args.reuse:
            con = sqlite3.connect(index)
            for title, text, vec in con.execute("SELECT title, text, vec FROM chunks"):
                known.setdefault(text, (title, vec))
            con.close()

        def embed(self, m, texts):
            missing = [t for t in texts if t not in keys]
            fresh = dict(zip(missing, real(self, m, missing))) if missing else {}
            hits[0] += len(texts) - len(missing)
            hits[1] += len(missing)
            import numpy as np
            return [np.frombuffer(keys[t], np.float32).tolist() if t in keys else fresh[t] for t in texts]

        Models.embed = embed

    commit = subprocess.run(["git", "-C", str(repo), "rev-parse", "--short", "HEAD"], capture_output=True,
                            text=True).stdout.strip()
    built = []
    for name in (NAME, LIBRARY):
        root = out / name
        if root.exists():
            shutil.rmtree(root)
        c = coll.Collection.create(name)
        files = c.files_dir
        (files / "cards").mkdir(parents=True)
        library = name == LIBRARY
        db = files / ("maine_data_library.duckdb" if library else "ocean_accounts.duckdb")
        if library:
            split_database(repo / "db" / "ocean_accounts.duckdb", out / ".main.duckdb", db)
            shutil.move(out / ".main.duckdb", out / NAME / "files" / "ocean_accounts.duckdb")
        for card in sorted((repo / "catalog" / "cards").glob("*.md")):
            if card.name.startswith("G") == library:
                shutil.copy2(card, files / "cards" / card.name)
        for src, dest in (LIBRARY_GUIDES if library else GUIDES).items():
            shutil.copy2(repo / src, files / dest)
        built.append(c)

    if args.reuse:
        model = built[0].settings["embed_model"]
        keys = {document_text(model, text, Path(title).stem): vec for text, (title, vec) in known.items()}

    for c in built:
        for p in c.files_dir.rglob("*"):  # zip keeps times to the second: whole seconds, so nothing looks changed
            if p.is_file():
                t = int(p.stat().st_mtime)
                os.utime(p, (t, t))
        report = c.update(lambda message, done, total: print(f"\r{message[:110]:<110}", end="", flush=True))
        print()
        if report["errors"]:
            sys.exit("Problems: " + "; ".join(report["errors"]))
        s = c.status()
        root = out / c.name
        (root / "pack.json").write_text(json.dumps({
            "name": c.name, "source": "maine-ocean-accounts-db", "commit": commit,
            "built": dt.date.today().isoformat(), "files": len(s["files"]), "passages": s["chunks"],
            "tables": s["tables"], "note": NOTE}, indent=2))
        con = sqlite3.connect(c.index_path)  # fold the write-ahead log into the index so it ships as one file
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        con.close()
        for leftover in ("index.sqlite-wal", "index.sqlite-shm", ".lock"):
            (root / leftover).unlink(missing_ok=True)
        print(f"{root}: {len(s['files'])} files, {s['chunks']:,} passages, {s['tables']} tables, {s['pending']} pending")
    if args.reuse:
        print(f"Reused {hits[0]} vectors, embedded {hits[1]} passages.")


if __name__ == "__main__":
    main()
