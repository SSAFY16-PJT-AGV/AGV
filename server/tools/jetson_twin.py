"""Open the team's UE 5.7 level in Jetson observation mode."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.error import URLError
from urllib.request import build_opener, ProxyHandler, Request

from server.tools.pi_control import ROOT


def tracking_url(token=None):
    http = build_opener(ProxyHandler({}))
    headers = {'Authorization': 'Bearer ' + token} if token else {}
    for port in (8789, 8788):
        url = 'http://127.0.0.1:%d/control/status' % port
        try:
            with http.open(Request(url, headers=headers), timeout=1.5) as response:
                state = json.load(response)
            if (state.get('source') == 'mqtt' and not state.get('enabled')
                    and state['vision']['tracking']['map_id'] == 'warehouse_01'):
                return 'ws://127.0.0.1:%d/ws/vision/n02' % port
        except (URLError, OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    raise RuntimeError('Jetson 관제 웹 연결을 확인하세요. start-pi-control.cmd를 먼저 실행하세요.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--editor', type=Path, default=Path(
        'C:/Program Files/Epic Games/UE_5.7/Engine/Binaries/Win64/UnrealEditor.exe'))
    parser.add_argument('--project', type=Path, default=ROOT.parent / 'AGV-Twin/agvSimulation.uproject')
    args = parser.parse_args()
    if not args.editor.is_file():
        raise RuntimeError('Unreal Editor 5.7이 필요합니다. 설치 경로가 다르면 --editor로 지정하세요.')
    project = args.project.resolve()
    level = project.parent / 'Content/AGV/NewMap.umap'
    if not project.is_file() or not level.is_file() or level.stat().st_size < 1024:
        raise RuntimeError('프로젝트와 Git LFS 에셋을 확인하세요. Content/AGV/NewMap.umap이 필요합니다.')
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(('AGV_TWIN_', 'AGV_SIM_'))}
    env.update(AGV_MAP_TRACKING='1', AGV_VISION_URL=tracking_url(env.get('AGV_OBSERVATION_API_TOKEN')))
    print('Jetson 위치 관측', env['AGV_VISION_URL'], '· NewMap에서 Play를 누르세요.')
    subprocess.Popen([str(args.editor.resolve()), str(project), '/Game/AGV/NewMap'], env=env)


if __name__ == '__main__':
    try:
        main()
    except (OSError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
