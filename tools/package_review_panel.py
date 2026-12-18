"""Build a reproducible extension ZIP using the panel's reviewed file list."""
import ast
import hashlib
import json
from pathlib import Path
import re
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / 'browser-extension' / 'spark-review-panel'


def build():
    tree = ast.parse((ROOT / 'spark_web' / 'server.py').read_text(encoding='utf-8'))
    files = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], 'id', '') == 'REVIEW_PANEL_FILES')
    if (len(set(files)) != len(files) or set(files) !=
            {p.name for p in PANEL.iterdir() if p.is_file() and p.suffix != '.md'}):
        raise ValueError('Check package file list before releasing')
    contents = {name: (PANEL / name).read_bytes() for name in files}
    manifest = json.loads(contents['manifest.json'])
    version = manifest['version']
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version):
        raise ValueError('Invalid panel version')
    references = [manifest['background']['service_worker'], manifest['side_panel']['default_path'],
                  *manifest['icons'].values(), *(name for script in manifest['content_scripts'] for name in script['js']),
                  *re.findall(r'(?:href|src)="([^"]+)"', contents['panel.html'].decode())]
    if not set(references) <= set(contents):
        raise ValueError('Missing panel resource')
    path = PANEL.parent / f'spark-review-panel-v{version}.zip'
    if not path.exists():
        with ZipFile(path, 'x') as package:
            for name, data in contents.items():
                package.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED, compresslevel=9)
    with ZipFile(path) as package:
        if package.namelist() != list(files) or any(package.read(k) != v for k, v in contents.items()):
            raise ValueError(f'Existing {path.name} differs. Preserve historical packages and bump version.')
    print(path.name, hashlib.sha256(path.read_bytes()).hexdigest())


if __name__ == '__main__':
    build()
