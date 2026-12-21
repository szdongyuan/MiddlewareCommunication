"""程序入口。"""
import sys

from PyQt5.QtWidgets import QApplication

from app.main_window import MainWindow


def main():
    """启动应用并显示主窗口。"""
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec_()


if __name__ == '__main__':
    sys.exit(main())
