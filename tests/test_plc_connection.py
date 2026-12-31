import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PyQt5.QtWidgets import QApplication, QMessageBox

from app.main_window import MainWindow, network_hint, parse_config
from app.service.plc_connection import PlcService


class ConnectionTests(unittest.TestCase):
    def test_ip_and_mask_validation(self):
        for ip, mask in [('192.168.0.256', '255.255.255.0'), ('192.168.0.255', '255.255.255.0'),
                         ('192.168.0.10', '255.0.255.0'), ('192.168.0.10', '0.0.0.255'),
                         ('192.168.0.10', '24'), ('192.168.0.10', '')]:
            with self.subTest(ip=ip, mask=mask), self.assertRaises(ValueError):
                parse_config(dict(plc_ip=ip, subnet_mask=mask))

    def test_mask_checks_selected_network(self):
        with patch('app.main_window.socket.socket') as sock:
            route = sock.return_value.__enter__.return_value
            route.getsockname.return_value = ('192.168.2.219', 50000)
            hint = network_hint('192.168.0.10', '255.255.255.0')
            self.assertIn('192.168.2.219', hint)
            self.assertIn('不在同一网段', hint)
            self.assertNotIn('不在同一网段', network_hint('192.168.0.10', '255.255.0.0'))

    def test_legacy_settings_save_and_reload(self):
        qt = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'plcconfig.json'
            path.write_text('{"plc_ip":"192.168.0.10","rack":"0","slot":"0","db":"1"}')
            with patch('app.utils.PLC_CONFIG_PATH', path), patch('app.main_window.PLC_CONFIG_PATH', path):
                window = MainWindow()
                self.assertNotIn('rack', window.inputs)
                self.assertNotIn('slot', window.inputs)
                self.assertEqual(window.inputs['subnet_mask'].text(), '255.255.255.0')
                window.inputs['subnet_mask'].setText('255.1.0.0')
                with patch.object(QMessageBox, 'warning') as warn:
                    window.plc_save_button.click()
                    warn.assert_called_once()
                self.assertIn('rack', json.loads(path.read_text()))
                window.inputs['subnet_mask'].setText('255.255.0.0')
                window.plc_save_button.click()
                window.close()
                self.assertEqual(json.loads(path.read_text()), dict(plc_ip='192.168.0.10',
                                 subnet_mask='255.255.0.0', db='1', interval='200'))
                reopened = MainWindow()
                self.assertEqual(reopened.inputs['subnet_mask'].text(), '255.255.0.0')
                reopened.close()
                qt.processEvents()

    def test_connect_uses_simple_client_settings(self):
        with patch('snap7.client.Client') as factory:
            plc = PlcService('127.0.0.1', 1)
            plc.connect()
            factory.return_value.set_connection_type.assert_not_called()
            factory.return_value.connect.assert_called_once_with('127.0.0.1', 0, 1, 102)
            self.assertIs(plc.client, factory.return_value)
            plc.disconnect()

    def test_failed_handshake_does_not_switch_slots(self):
        with patch('snap7.client.Client') as factory:
            factory.return_value.connect.side_effect = RuntimeError('ISO connection failed')
            plc = PlcService('127.0.0.1', 1)
            with self.assertRaisesRegex(RuntimeError, 'ISO connection failed'):
                plc.connect()
            factory.assert_called_once()
            factory.return_value.connect.assert_called_once_with('127.0.0.1', 0, 1, 102)
            factory.return_value.destroy.assert_called_once()
            self.assertIsNone(plc.client)

    def test_unreachable_peer_is_not_retried(self):
        with patch('snap7.client.Client') as factory:
            factory.return_value.connect.side_effect = RuntimeError(b'TCP : Unreachable peer')
            plc = PlcService('127.0.0.1', 1)
            with self.assertRaisesRegex(ConnectionError, '127.0.0.1:102'):
                plc.connect()
            factory.assert_called_once()
            factory.return_value.destroy.assert_called_once()
            self.assertIsNone(plc.client)
