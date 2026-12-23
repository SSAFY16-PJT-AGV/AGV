"""Create one TeamServe session, install public credentials, then stop."""
import argparse
from .transit_setup import init, stage, _directory


def main():
    parser=argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--host',default='70.12.226.94')
    args=parser.parse_args()
    print('1/2 Jetson에서 서명 요청서 생성. 개인 키는 Jetson에만 보관합니다.',flush=True)
    ticket=init(args.host)
    print('2/2 Jetson에 공개 인증서와 통신 중계기를 전송합니다. 다시 로그인하세요.',flush=True)
    stage(ticket)
    print('인증서 준비 완료. 구동 없음.',_directory(ticket).name,flush=True)


if __name__=='__main__':
    main()
