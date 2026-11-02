"""Print deterministic, secret-free source fingerprints. Never reads runtime data."""
from pathlib import Path
import hashlib
import json


def manifest(root):
    root = Path(root)
    included = []
    for directory in ('ahsan_os', 'alembic', 'tests', 'tools'):
        included.extend((root / directory).rglob('*.py'))
    for name in ('pyproject.toml', 'requirements.txt', 'VERSION.txt', 'Procfile'):
        included.append(root / name)
    included.extend(root.glob('*.py'))
    return {str(path.relative_to(root)).replace('\\', '/'):
            hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(included) if path.is_file() and '__pycache__' not in path.parts}


if __name__ == '__main__':
    print(json.dumps(manifest(Path(__file__).resolve().parents[1]), indent=2, sort_keys=True))
