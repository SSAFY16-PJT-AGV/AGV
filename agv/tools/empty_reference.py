"""이미 비어 있음을 확인한 선반 사진에서 장비별 기준값을 출력한다. 장비 I/O 없음."""
import argparse
import json
import sys

import cv2
import numpy as np

from .. import robotcfg
from ..nav import NavMap
from ..perception.shelf import ShelfLayout, camera_from_config, load_config, perceive_shelf
from ..task.executor import scaled_camera


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robot', required=True, type=robotcfg.check_id)
    parser.add_argument('--map', required=True)
    parser.add_argument('--image', required=True, help='정지 상태에서 찍은 원본 사진')
    parser.add_argument('--shelf', required=True)
    parser.add_argument('--slot', type=int, required=True)
    parser.add_argument('--pan', type=float, required=True, help='촬영한 시점의 1번 축 각도')
    parser.add_argument('--tilt', type=float, required=True, help='촬영한 시점의 5번 축 각도')
    parser.add_argument('--confirmed-empty', action='store_true', required=True,
                        help='사진 촬영 당시 해당 칸이 비었음을 직접 확인했을 때만 지정')
    args = parser.parse_args(argv)
    try:
        cfg = load_config(robot=args.robot)
        layout = ShelfLayout.from_map(cfg, NavMap.load(args.map))
        if (not 1 <= args.slot <= len(layout.shelves.get(args.shelf, ()))
                or not np.isfinite([args.pan, args.tilt]).all()):
            raise ValueError('선반, 칸 번호와 촬영 각도를 확인하세요.')
        img = cv2.imdecode(np.fromfile(args.image, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError('사진을 읽지 못했습니다.')
        cam = scaled_camera(camera_from_config(cfg, args.robot), img.shape[1::-1])
        result = perceive_shelf(img, cfg, cam, {'1': args.pan, '5': args.tilt}, layout,
                                expect_shelf=args.shelf, reference_slot=args.slot)
        if 'empty_reference' not in result:
            raise ValueError('칸 위치, 빈 공간 또는 배경의 무늬를 확인할 수 없습니다.')
    except (ValueError, OSError, KeyError, cv2.error) as exc:
        print('빈칸 기준값 생성 실패. %s' % exc, file=sys.stderr)
        return 1
    print(json.dumps({'empty_references': {args.shelf: {str(args.slot): result['empty_reference']}}},
                     ensure_ascii=False))
    return 0


if __name__ == '__main__':
    sys.exit(main())
