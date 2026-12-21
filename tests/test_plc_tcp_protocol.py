import unittest

from app.plc_tcp_protocol import JsonLines, encode_command


class PlcProtocolTests(unittest.TestCase):
    # 验证拆包和消息解析。
    def test_framing_and_fragmentation(self):
        data = encode_command('start_forward', 'r1', sn_codes=['1', '2', '3', '4'])
        parser = JsonLines()
        self.assertEqual(parser.feed(data[:8]), [])
        self.assertEqual(parser.feed(data[8:])[0]['request_id'], 'r1')

    # 验证无效消息会被拒绝。
    def test_rejects_invalid_messages(self):
        with self.assertRaises(ValueError):
            encode_command('abort', 'r')
        with self.assertRaises(ValueError):
            encode_command('start_forward', 'r', sn_codes=['1'])
        with self.assertRaises(ValueError):
            JsonLines().feed(b'x' * 4097)
        with self.assertRaises(ValueError):
            JsonLines().feed(b'[]\n')
