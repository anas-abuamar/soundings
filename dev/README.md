# For developers

Nothing here is needed to use Soundings; none of it is in the downloads.

- `tests/`: the automated tests. A fake model server stands in for Ollama, so they run anywhere in a few seconds:
  `uv run pytest -q` from the repository root.
- `package.sh`: builds the release zips (`dev/package.sh`, and `dev/package.sh --lab` for the Blue Economy edition).
- `build_ocean_pack.py`: builds the two ready-made Maine collections from the maine-ocean-accounts-db repository.
- The guide's last part, "Making a release", has the whole recipe.
