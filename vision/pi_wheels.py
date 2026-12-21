"""Download and verify the N02 Linux aarch64 wheels for CPython 3.13."""
import hashlib
from pathlib import Path
import tempfile
from urllib.request import urlopen


_NUMPY = 'numpy-2.2.6-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl'
_OPENCV = 'opencv_python_headless-4.12.0.88-cp37-abi3-manylinux2014_aarch64.manylinux_2_17_aarch64.whl'
WHEELS = {
    _NUMPY: (14010719, 'f92729c95468a2f4f15e9bb94c432a9229d0d50de67304399627a943201baa2f'),
    _OPENCV: (33145800, 'aeb4b13ecb8b4a0beb2668ea07928160ea7c2cd2d9b5ef571bbee6bafe9cc8d0'),
}
_PREFIX = 'https://files.pythonhosted.org/packages/'
_URLS = {
    _NUMPY: _PREFIX + '85/c5/e19c8f99d83fd377ec8c7e0cf627a8049746da54afc24ef0a0cb73d5dfb5/' + _NUMPY,
    _OPENCV: _PREFIX + '69/4e/116720df7f1f7f3b59abc608ca30fbec9d2b3ae810afe4e4d26483d9dfa0/' + _OPENCV,
}
_CHUNK = 1024 * 1024


def verify(path):
    """Reject unknown wheels, truncated downloads and digest mismatches."""
    path = Path(path)
    if path.name not in WHEELS:
        raise ValueError('Unknown N02 wheel: ' + path.name)
    size, expected = WHEELS[path.name]
    if path.stat().st_size != size:
        raise ValueError('Wrong wheel size: ' + path.name)
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(_CHUNK), b''):
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError('Wrong SHA-256: ' + path.name)


def main():
    folder = Path(__file__).resolve().parents[1] / '.venv' / 'n02-wheels'
    folder.mkdir(parents=True, exist_ok=True)
    for name, url in _URLS.items():
        target = folder / name
        if target.is_file():
            try:
                verify(target)
            except ValueError:
                pass
            else:
                print('Verified existing', name, flush=True)
                continue
        print('Downloading', name, flush=True)
        with tempfile.TemporaryDirectory(dir=str(folder)) as temp:
            staged = Path(temp) / name
            with urlopen(url, timeout=60) as response, staged.open('xb') as dest:
                if response.geturl() != url:
                    raise ValueError('Unexpected download redirect')
                for chunk in iter(lambda: response.read(_CHUNK), b''):
                    if dest.tell() + len(chunk) > WHEELS[name][0]:
                        raise ValueError('Oversized wheel: ' + name)
                    dest.write(chunk)
            verify(staged)
            staged.replace(target)
        print('Verified download', name, flush=True)


if __name__ == '__main__':
    main()
