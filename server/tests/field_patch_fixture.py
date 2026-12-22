"""Reproduce the two alternative V2 patches only on their original input."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
PATCH_BASE = 'ef9e60001a0eb67c21fb81ea10c262eec343a4e6'


def copy_patch_fixture(source, target, *, mat=False):
    parts = ('agv', 'maps', 'sim', 'mapping') if mat else ('agv',)
    if source.resolve() != ROOT:
        # An explicit separate field-run checkout remains a supported input.
        for part in parts:
            shutil.copytree(source / part, target / part,
                            ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
        return
    # main already contains newer navigation code. Applying the historical
    # patches to it would test neither the patch nor the integrated product.
    raw = subprocess.run(['git', 'archive', PATCH_BASE, *parts], cwd=ROOT,
                         env=os.environ.copy(), check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw), mode='r:') as archive:
        for entry in archive:
            if (not (entry.isfile() or entry.isdir()) or Path(entry.name).parts[0] not in parts
                    or '..' in Path(entry.name).parts):
                raise ValueError('unexpected field fixture path')
            archive.extract(entry, target, filter='data')
