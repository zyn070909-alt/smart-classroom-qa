import argparse
import multiprocessing


def main():
    parser = argparse.ArgumentParser(description='智能课堂督导问答系统')
    parser.add_argument('--demo', action='store_true', help='模拟画面与统计，不启用摄像头')
    args = parser.parse_args()
    from classroom.gui import App
    App(demo=args.demo).run()


if __name__ == '__main__':
    multiprocessing.freeze_support()
    main()
