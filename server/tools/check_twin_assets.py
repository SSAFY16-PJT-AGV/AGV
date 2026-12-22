"""Check the team's UE 5.7 NewMap checkout before installing dependencies."""
from pathlib import Path
import sys


def check_assets(project):
    content = Path(project) / 'Content'
    if not (content / 'AGV/NewMap.umap').is_file():
        raise ValueError('Content/AGV/NewMap.umap missing')
    # World Partition loads these separately even when the level itself opens.
    for folder, minimum in (('__ExternalActors__', 556), ('__ExternalObjects__', 5)):
        count = sum(1 for _ in (content / folder).rglob('*.uasset'))
        if count < minimum:
            raise ValueError(f'{folder} incomplete ({count}/{minimum})')
    files = [p for p in content.rglob('*') if p.suffix.lower() in ('.umap', '.uasset')]
    if len(files) < 900:
        raise ValueError(f'Content incomplete ({len(files)}/900)')
    for path in files:
        if path.stat().st_size < 256:
            raise ValueError(f'missing asset or Git LFS pointer: {path.relative_to(content)}')
    return len(files)


if __name__ == '__main__':
    try:
        print('Unreal assets checked:', check_assets(sys.argv[1]))
    except (ValueError, OSError) as exc:
        sys.exit(f'{exc}. Extract the complete package or run git lfs pull in AGV-Twin.')
