"""Prepare the local Windows environment without starting any hardware."""
from contextlib import contextmanager
from hashlib import file_digest, sha256
from importlib import metadata
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from server.tools.check_twin_assets import check_assets


ROOT = Path(__file__).resolve().parents[2]
VISION = ('numpy==2.5.5', 'opencv-python-headless==4.10.0.84')


def _pip(*args):
    if Path(sys.prefix).resolve() != (ROOT / '.venv').resolve():
        raise RuntimeError('프로젝트의 AGV.cmd로 실행하세요. 다른 Python에는 설치하지 않습니다.')
    try:
        subprocess.run([sys.executable, '-B', '-m', 'pip', 'install',
                        '--disable-pip-version-check', '--no-input', *args], cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        raise RuntimeError('패키지 설치 실패. 인터넷 연결과 위의 pip 오류를 확인하고 다시 실행하세요.') from exc


def ensure_base():
    """Check local package metadata before consulting pip or any package index."""
    if sys.version_info[:2] != (3, 12):
        raise RuntimeError('Python 3.12가 필요합니다. 기존 .venv의 버전과 AGV_PYTHON을 확인하세요.')
    requirements = ROOT / 'server/requirements.txt'
    pins = [line.split('#', 1)[0].strip() for line in requirements.read_text(encoding='utf-8').splitlines()]
    try:
        if all(metadata.version(name) == version for name, version in
               (pin.split('==', 1) for pin in (*pins, *VISION) if pin)):
            return
    except metadata.PackageNotFoundError:
        pass
    print('관제 서버와 카메라용 패키지를 설치합니다.', flush=True)
    _pip('-r', str(requirements), *VISION)


def _isolated(folder, requirement, module, *options):
    target = ROOT / '.venv' / folder
    name, version = requirement.split('==')
    if (target / module).is_file() and any(
            dist.name == name and dist.version == version
            for dist in metadata.distributions(path=[str(target)])):
        return
    print(f'{requirement} 설치 · {target}', flush=True)
    _pip('--upgrade', '--target', str(target), *options, requirement)


def ensure_demo():
    """aMQTT has its own dependency versions and must not replace the server's."""
    _isolated('broker-deps', 'amqtt==0.11.3', 'amqtt/broker.py')


@contextmanager
def _build_project(project):
    """Keep non-ASCII project paths out of MSVC response files on Windows."""
    if sys.platform != 'win32' or str(project).isascii():
        yield project
        return
    import _winapi

    folder = Path(tempfile.mkdtemp(prefix='agv-ue-'))
    alias = folder / 'Twin'
    try:
        if not str(folder).isascii():
            raise RuntimeError('프로젝트 또는 TEMP 폴더에 영문 경로를 사용하세요.')
        try:
            _winapi.CreateJunction(str(project.parent), str(alias))
        except OSError as exc:
            raise RuntimeError('빌드 경로 연결 실패. 프로젝트를 짧은 영문 경로에서 실행하세요.') from exc
        short = alias / project.name
        if not alias.is_junction() or not short.samefile(project):
            raise RuntimeError('Unreal 프로젝트의 임시 빌드 경로를 확인할 수 없습니다.')
        yield short
    finally:
        # Never recursively delete the target, only remove the temporary junction.
        if alias.is_junction() or alias.is_dir():
            alias.rmdir()
        folder.rmdir()


def _file_fingerprint(path):
    if not path.is_file():
        return None
    with path.open('rb') as source:
        return file_digest(source, 'sha256').hexdigest()


def _build_inputs(project, engine):
    """Fingerprint project build inputs and the selected engine installation."""
    files = [project, engine / 'Build/Build.version',
             engine / 'Binaries/Win64/UnrealEditor.modules']
    for folder in ('Source', 'Config'):
        files.extend(path for path in (project.parent / folder).rglob('*') if path.is_file())
    digest = sha256()
    for path in sorted(files):
        digest.update(str(path).encode('utf-8') + b'\0')
        digest.update((_file_fingerprint(path) or 'missing').encode('ascii') + b'\0')
    return digest.hexdigest()


def _build_stamp(inputs, dll):
    return dict(inputs=inputs, dll=_file_fingerprint(dll),
                modules=_file_fingerprint(dll.with_name('UnrealEditor.modules')))


def ensure_unreal(*, refresh=False):
    """Validate content and let Unreal Build Tool check changed build inputs."""
    from server.tools.live_unreal import _default_editor

    twin = ROOT / 'AGV-Twin'
    project = twin / 'agvSimulation.uproject'
    if not project.is_file() or not (twin / 'Source/agvSimulation/Private/AGVLocalEndpoint.h').is_file():
        raise RuntimeError('AGV-Twin 프로젝트와 통신 모듈이 없습니다. 전체 패키지를 확인하세요.')
    try:
        check_assets(twin)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'Unreal 콘텐츠 누락 · {exc}. Git LFS로 git lfs pull을 실행하거나 '
                           '전체 콘텐츠가 포함된 배포본을 사용하세요.') from exc
    editor = _default_editor()
    if not editor.is_file():
        raise RuntimeError('Unreal Engine 5.7이 필요합니다. AGV_UE_ROOT에 UE_5.7 설치 폴더를 지정하세요.')
    engine = editor.parents[2]
    info = engine / 'Build/Build.version'
    if info.is_file():
        version = json.loads(info.read_text(encoding='utf-8-sig'))
        if (version.get('MajorVersion'), version.get('MinorVersion')) != (5, 7):
            raise RuntimeError('AGV_UE_ROOT가 Unreal Engine 5.7 설치 폴더인지 확인하세요.')
    dll = twin / 'Binaries/Win64/UnrealEditor-agvSimulation.dll'
    stamp = dll.with_name('AGV-build.json')
    inputs = _build_inputs(project, engine)
    if not refresh and dll.is_file():
        try:
            if json.loads(stamp.read_text(encoding='utf-8')) == _build_stamp(inputs, dll):
                return
        except (OSError, ValueError):
            pass  # Missing or interrupted preparation must run Unreal Build Tool again.
    stamp.unlink(missing_ok=True)
    build = engine / 'Build/BatchFiles/Build.bat'
    if not build.is_file():
        raise RuntimeError(f'Unreal 빌드 도구가 없습니다. UE 5.7 설치를 확인하세요. {build}')
    print('Unreal 5.7 모듈을 확인하고 필요한 변경을 빌드합니다.', flush=True)
    with _build_project(project) as source:
        result = subprocess.run([str(build), 'agvSimulationEditor', 'Win64', 'Development',
                                 f'-Project={source}', '-WaitMutex', '-NoXGE', '-NoUBA',
                                 '-NoFASTBuild', '-NoSNDBS', '-MaxParallelActions=4'], cwd=source.parent)
    if result.returncode or not dll.is_file():
        raise RuntimeError('Unreal 모듈 빌드 실패. Visual Studio의 C++ 게임 개발 도구와 위 로그를 확인하세요.')
    if inputs != _build_inputs(project, engine):
        raise RuntimeError('Unreal 빌드 중 소스가 변경되었습니다. 7번으로 다시 준비하세요.')
    stamp.write_text(json.dumps(_build_stamp(inputs, dll)), encoding='utf-8')


def main():
    try:
        ensure_base()
        if sys.argv[1:] == ['--setup-twin']:
            ensure_demo()
            _isolated('jetson-check-deps', 'paho-mqtt==1.6.1', 'paho/mqtt/client.py', '--no-deps')
            ensure_unreal(refresh=True)
            print('Unreal과 시연 환경을 준비했습니다. AGV.cmd로 실행하세요.')
    except (RuntimeError, OSError, ValueError) as exc:
        print(f'설치 오류 · {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
