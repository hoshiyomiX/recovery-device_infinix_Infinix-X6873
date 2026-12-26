"""Verify the archived donor independently of recovery installation decisions."""
import argparse
import hashlib
import json
from pathlib import Path


DONOR = Path(__file__).resolve().parents[1]/'config/sp02/donor.json'
DONOR_PIN = 'e40e7ad33551bd4a343c5fd26117cddad948093e0ff86aac4e107c0478fdee7c'
MANIFEST = 'BLOB_MANIFEST.json'


def load_assets(root: Path) -> dict[str, dict]:
    if any(p.is_symlink() for p in (root, *root.parents, root/MANIFEST)):
        raise ValueError('symlink in archive path')
    provenance = DONOR.read_bytes()
    if hashlib.sha256(provenance).hexdigest() != DONOR_PIN:
        raise ValueError('donor provenance changed')
    pins = json.loads(provenance)
    if not (root/MANIFEST).is_file():
        raise ValueError('missing regular manifest')
    raw = (root/MANIFEST).read_bytes()
    if hashlib.sha256(raw).hexdigest() != pins['manifest_sha256']:
        raise ValueError('unreviewed donor manifest')
    assets = {x['path']: x for x in json.loads(raw)['assets']}
    rows = ''.join(f"{x['mode']:04o}\t{x['size']}\t{x['sha256']}\t{path}\t{x['source']}\n"
                   for path, x in sorted(assets.items()))
    if len(assets) != 490 or hashlib.sha256(rows.encode()).hexdigest() != pins['metadata_sha256']:
        raise ValueError('asset inventory mismatch')
    return assets


def verify_archive(root: Path) -> list[str]:
    try:
        assets = load_assets(root)
        remaining = set(assets) | {MANIFEST}
        parents = {p for name in remaining for p in Path(name).parents}
        pending = [root]
        while pending:
            for path in pending.pop().iterdir():
                rel = path.relative_to(root)
                if path.is_symlink():
                    return [f'symlink: {rel}']
                if path.is_dir() and rel in parents:
                    pending.append(path)
                    continue
                if str(rel) not in remaining or not path.is_file():
                    return [f'unexpected: {rel}']
                remaining.remove(str(rel))
                record = assets.get(str(rel))
                mode = record['mode'] if record else 0o644
                # Git tracks the owner's execute bit even under umask 077.
                if (path.stat().st_mode & 0o100) != (mode & 0o100):
                    return [f'executable bits: {rel}']
                if record:
                    if path.stat().st_size != record['size']:
                        return [f'size: {rel}']
                    with path.open('rb') as stream:
                        if hashlib.file_digest(stream, 'sha256').hexdigest() != record['sha256']:
                            return [f'digest: {rel}']
        return [f'missing: {name}' for name in sorted(remaining)]
    except (ValueError, OSError) as exc:
        return [str(exc)]


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['verify'])
    parser.add_argument('--root', type=Path, required=True)
    root = parser.parse_args().root
    errors = verify_archive(root)
    if errors:
        raise SystemExit('\n'.join(errors))
    records = load_assets(root).values()
    print(f"assets={len(records)} bytes={sum(x['size'] for x in records)} "
          f"modules={sum(x['kind'] == 'module' for x in records)} unexpected=0")
