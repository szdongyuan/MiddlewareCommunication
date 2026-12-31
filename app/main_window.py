"""PLC 到希听的简单桥接界面。"""
import queue
import select
import socket
import threading
import time
from datetime import datetime
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (QGridLayout, QGroupBox, QHBoxLayout,
                             QLabel, QLineEdit, QMainWindow, QMessageBox,
                             QPlainTextEdit, QPushButton, QVBoxLayout, QWidget)

from app.service.plc_connection import PlcService
from app.plc_workflow import PlcWorkflow
from app.plc_tcp_protocol import JsonLines, encode_command
from app.service.log_manager import LogManager
from app.utils import load_config, save_config, PLC_CONFIG_PATH, TCP_CONFIG_PATH
from app.style import STYLESHEET

PLC_FIELDS = [
    ('plc_ip', 'PLC IP', ''), ('subnet_mask', '子网掩码', '255.255.255.0'),
    ('db', 'DB 块号', '1'), ('interval', '轮询间隔（毫秒）', '200'),
]
TCP_FIELDS = [
    ('a_host', '希听地址', '127.0.0.1'), ('a_port', '希听端口', '9000'),
]
FIELDS = PLC_FIELDS + TCP_FIELDS
PLC_KEYS = tuple(key for key, _, _ in PLC_FIELDS)
TCP_KEYS = tuple(key for key, _, _ in TCP_FIELDS)


def plc_network(ip, mask):
    """检查 PLC IPv4 地址和连续的点分十进制子网掩码。"""
    try:
        address = IPv4Address(ip)
    except ValueError:
        raise ValueError('PLC IP 格式错误，例如 192.168.0.10') from None
    try:
        network = IPv4Network((address, mask), strict=False)
    except ValueError:
        raise ValueError('子网掩码无效，例如 255.255.255.0') from None
    if str(network.netmask) != mask or network.prefixlen == 0:
        raise ValueError('请填写有效的子网掩码，例如 255.255.255.0')
    if address.is_multicast or address.is_unspecified or int(address) == 0xffffffff or (
            network.prefixlen < 31 and address in (network.network_address, network.broadcast_address)):
        raise ValueError('请填写 PLC 的主机 IP，不能使用网络地址、广播地址或组播地址')
    return network


def network_hint(ip, mask):
    """查询系统为目标选择的本机地址，不发送数据也不修改网卡。"""
    network = plc_network(ip, mask)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
            route.connect((ip, 102))
            local = route.getsockname()[0]
    except OSError as exc:
        return f'无法确定到 PLC {ip} 的本机出口，请检查网线和网卡配置（{exc}）'
    text = f'PLC {ip}，子网掩码 {mask}，本机出口 IP {local}'
    if IPv4Address(local) not in network:
        text += '。不在同一网段，请核对网口或跨网段路由'
    return text


def parse_config(values):
    """保存时只检查当前分组，连接时检查所有字段。"""
    result = {key: value.strip() for key, value in values.items()}
    if 'plc_ip' in result:
        plc_network(result['plc_ip'], result['subnet_mask'])
    if 'a_host' in result and not result['a_host']:
        raise ValueError('希听地址不能为空')
    for name in ('db', 'interval', 'a_port'):
        if name not in result:
            continue
        try:
            result[name] = int(result[name])
        except ValueError:
            raise ValueError(f'{name} 必须填写整数') from None
    if 'db' in result and not 1 <= result['db'] <= 65535:
        raise ValueError('DB 块号应为 1–65535')
    if 'interval' in result and result['interval'] < 50:
        raise ValueError('轮询间隔至少 50 毫秒')
    if 'a_port' in result and not 1 <= result['a_port'] <= 65535:
        raise ValueError('希听端口应为 1–65535')
    return result

class MainWindow(QMainWindow):
    def __init__(self):
        """创建主界面并加载配置。"""
        super().__init__()
        self.setWindowTitle('PLC 通信桥接')
        self.setWindowIcon(QIcon(str(Path(__file__).resolve().parent.parent / 'resources' / 'ting.ico')))
        self.resize(780, 680)
        self.setMinimumSize(680, 580)
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.inputs = {}
        self.closing = False
        self.logger = LogManager.set_log_handler('core')
        try:
            saved = load_config(PLC_KEYS, TCP_KEYS)
        except (OSError, ValueError) as exc:
            QMessageBox.critical(self, '配置读取失败', str(exc))
            saved = {}
        central = QWidget()
        central.setObjectName('centralWidget')
        self.setCentralWidget(central)
        self.setStyleSheet(STYLESHEET)
        outer = QVBoxLayout(central)
        plc = QGroupBox('PLC（西门子 S7，项目7 · MB20 / MB22）')
        a = QGroupBox('希听（TCP 服务端）')
        plc_grid, a_grid = QGridLayout(plc), QGridLayout(a)
        outer.addWidget(plc)
        outer.addWidget(a)
        for grid, fields in ((plc_grid, PLC_FIELDS), (a_grid, TCP_FIELDS)):
            for i, (key, label, default) in enumerate(fields):
                row, col = divmod(i, 2)
                field = QLineEdit(str(saved.get(key, default)))
                self.inputs[key] = field
                grid.addWidget(QLabel(label), row, col * 2)
                grid.addWidget(field, row, col * 2 + 1)
                grid.setColumnStretch(col * 2 + 1, 1)
        self.inputs['subnet_mask'].setToolTip('用于核对本机出口 IP 与 PLC 的网段，不修改电脑或 PLC 的网络设置。')
        self.plc_save_button = QPushButton('保存 PLC 配置')
        self.plc_save_button.clicked.connect(lambda: self.save(PLC_KEYS, PLC_CONFIG_PATH, 'PLC'))
        plc_grid.addWidget(self.plc_save_button, 2, 0, 1, 4, Qt.AlignLeft)
        self.tcp_save_button = QPushButton('保存希听配置')
        self.tcp_save_button.clicked.connect(lambda: self.save(TCP_KEYS, TCP_CONFIG_PATH, '希听'))
        a_grid.addWidget(self.tcp_save_button, 1, 0, 1, 4, Qt.AlignLeft)
        buttons = QHBoxLayout()
        self.start_button = QPushButton('启动连接和监听')
        self.start_button.clicked.connect(self.start)
        self.disconnect_button = QPushButton('断开连接')
        self.disconnect_button.setEnabled(False)
        self.disconnect_button.clicked.connect(self.disconnect_plc)
        self.status = QLabel('未运行')
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.disconnect_button)
        buttons.addStretch()
        buttons.addWidget(self.status)
        buttons.addWidget(QLabel('上位机心跳 M22.2'))
        self.heartbeat_value = QLabel('—')
        self.heartbeat_value.setToolTip('从 PLC 读回的上位机心跳值')
        buttons.addWidget(self.heartbeat_value)
        outer.addLayout(buttons)
        outer.addWidget(QLabel('日志'))
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setContextMenuPolicy(Qt.CustomContextMenu)
        self.log.customContextMenuRequested.connect(self.show_log_menu)
        outer.addWidget(self.log, 1)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.drain)
        self.timer.start(100)

    def show_log_menu(self, pos):
        """显示日志右键菜单。"""
        menu = self.log.createStandardContextMenu()
        menu.addSeparator()
        menu.addAction('清空日志', self.log.clear)
        menu.exec_(self.log.mapToGlobal(pos))

    def emit(self, kind, text):
        """记录日志并向界面发送事件。"""
        if kind == 'log':
            timestamp = datetime.now().strftime('%H:%M:%S.%f')[:-3]
            self.logger.info(text)
            text = f'{timestamp} {text}'
        self.events.put((kind, text))

    def save(self, keys, path, name):
        """保存选定的连接配置。"""
        values = {key: self.inputs[key].text().strip() for key in keys}
        try:
            parse_config(values)
            save_config(values, path, keys)
        except ValueError as exc:
            QMessageBox.warning(self, '配置错误', str(exc))
            return
        except OSError as exc:
            QMessageBox.critical(self, '保存失败', str(exc))
            return
        self.log.appendPlainText(time.strftime('%H:%M:%S ') + f'{name} 配置已保存')
        self.logger.info('%s 配置已保存', name)

    def start(self):
        """检查配置并启动通信线程。"""
        try:
            values = {key: field.text().strip() for key, field in self.inputs.items()}
            config = parse_config(values)
        except ValueError as exc:
            QMessageBox.critical(self, '配置错误', str(exc))
            return
        self.stop_event.clear()
        self.start_button.setEnabled(False)
        self.plc_save_button.setEnabled(False)
        self.tcp_save_button.setEnabled(False)
        self.disconnect_button.setEnabled(True)
        for field in self.inputs.values():
            field.setEnabled(False)
        self.worker = threading.Thread(target=self.run_bridge, args=(config,), daemon=True)
        self.worker.start()

    def disconnect_plc(self):
        """请求退出通信线程并断开连接。"""
        self.stop_event.set()
        self.disconnect_button.setEnabled(False)
        self.status.setText('正在断开连接')

    def closeEvent(self, event):
        """关闭窗口前等待通信线程退出。"""
        if self.worker and self.worker.is_alive():
            self.closing = True
            self.disconnect_plc()
            event.ignore()
        else:
            event.accept()

    def run_bridge(self, config):
        """连接 PLC 和希听，在同一线程内处理心跳、指令及回复。"""
        plc = PlcService(config['plc_ip'], config['db'])
        sock = None
        layout_checked = False
        heartbeat_started = False

        def log(text):
            """将通信进度发给界面。"""
            self.emit('log', text)

        def send(action, request_id, **fields):
            """按行发送一条希听指令。"""
            sock.sendall(encode_command(action, request_id, **fields))
            log('发送希听指令：' + action)

        try:
            # 先确认项目7地址可读，连接本身不清除上一轮结果。
            log(network_hint(config['plc_ip'], config['subnet_mask']))
            plc.signal_log = log
            plc.connect()
            plc.check_layout()
            layout_checked = True
            # 先清除断线前可能遗留的待机位，等待本次初始化。
            plc.write_bit('TesterStatus', False)
            log(f"PLC 已连接，使用 MB20、MB22 和 DB{config['db']}")
            sock = socket.create_connection((config['a_host'], config['a_port']), timeout=5)
            sock.settimeout(1)
            self.emit('status', 'PLC 与希听已连接')
            log('希听已连接，等待 PLC 初始化 M20.2')
            flow = PlcWorkflow(plc, send, log)
            parser = JsonLines()
            last_heartbeat = None
            heartbeat, next_heartbeat = False, time.monotonic()
            while not self.stop_event.is_set():
                # 只显示本机心跳的回读值，不等待 PLC 发送心跳。
                inputs = plc.read_inputs()
                if plc.tester_heartbeat != last_heartbeat:
                    last_heartbeat = plc.tester_heartbeat
                    self.emit('heartbeat', '1' if last_heartbeat else '0')
                now = time.monotonic()
                if now >= next_heartbeat:
                    heartbeat = not heartbeat
                    plc.write_bit('TesterHeartbeat', heartbeat)
                    heartbeat_started = True
                    next_heartbeat += 0.5
                    if next_heartbeat <= now:
                        next_heartbeat = now + 0.5

                # 先处理 PLC 指令，再处理同一轮收到的 TCP 数据。
                flow.check_plc_signals(inputs)
                if select.select([sock], [], [], 0)[0]:
                    data = sock.recv(65536)
                    if not data:
                        raise ConnectionError('希听连接已断开')
                    for message in parser.feed(data):
                        flow.receive(message)
                delay = min(config['interval'] / 1000, 0.1, next_heartbeat - time.monotonic())
                self.stop_event.wait(max(0, delay))
        except Exception as exc:
            self.logger.exception('通信中断')
            log(f'通信中断：{exc}。请检查后重新连接并初始化。')
        finally:
            # 不伪造完成信号，不清空已发布的结果。
            if layout_checked:
                try:
                    plc.write_bit('TesterStatus', False)
                except Exception as exc:
                    log(f'无法复位待机位 M22.7，请检查 PLC 连接：{exc}')
            if sock:
                sock.close()
            if heartbeat_started:
                try:
                    plc.write_bit('TesterHeartbeat', False)
                except Exception as exc:
                    log(f'复位心跳失败：{exc}')
            try:
                plc.disconnect()
            except Exception as exc:
                log(f'断开 PLC 失败：{exc}')
            self.emit('done', '已断开')

    def drain(self):
        """将线程事件更新到界面。"""
        try:
            while True:
                kind, text = self.events.get_nowait()
                if kind == 'log':
                    self.log.appendPlainText(text)
                elif kind == 'status':
                    self.status.setText(text)
                elif kind == 'heartbeat':
                    self.heartbeat_value.setText(text)
                elif kind == 'done':
                    self.status.setText(text)
                    self.heartbeat_value.setText('—')
                    self.start_button.setEnabled(True)
                    self.plc_save_button.setEnabled(True)
                    self.tcp_save_button.setEnabled(True)
                    self.disconnect_button.setEnabled(False)
                    for field in self.inputs.values():
                        field.setEnabled(True)
                    if self.closing:
                        QTimer.singleShot(100, self.close)
        except queue.Empty:
            pass
