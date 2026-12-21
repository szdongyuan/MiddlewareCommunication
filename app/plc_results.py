"""按希听的判定编码各工位的结果，不计算总判定。"""
import struct


def _encode_direction(verdict, value):
    """只接受有效判定和有限的 REAL 数值。"""
    if verdict not in ('OK', 'NG') or type(value) not in (float, int):
        return None
    if not -3.4028234663852886e38 <= value <= 3.4028234663852886e38:
        return None
    return struct.pack('>hf', 1 if verdict == 'OK' else 2, value)


def encode_station_results(stations, station_count, round_id):
    """返回四行紧凑数据和缺项清单。未参测工位填 -1，不算缺项。"""
    if type(station_count) is not int or not 1 <= station_count <= 4:
        raise ValueError('工位数量必须为 1 至 4')
    if not isinstance(stations, list) or not round_id:
        raise ValueError('缺少工位列表或轮次编号')
    indexed = {}
    for item in stations:
        if not isinstance(item, dict) or item.get('round_id') != round_id:
            raise ValueError('工位结果与本轮编号不一致')
        number = item.get('station')
        if type(number) is not int or not 1 <= number <= station_count or number in indexed:
            raise ValueError('工位编号无效或重复')
        indexed[number] = item

    rows, missing = [], []
    for number in range(1, 5):
        item = indexed.get(number, {})
        row = bytearray()
        for direction, label in (('forward', '正转'), ('reverse', '反转')):
            field = _encode_direction(item.get(direction), item.get(direction + '_spl'))
            if field is None:
                field = struct.pack('>hf', -1, -1.0)
                if number <= station_count:
                    missing.append(f'工位 {number} {label}')
            row.extend(field)
        rows.append(row)
    return rows, missing
