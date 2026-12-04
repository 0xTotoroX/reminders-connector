"""[INPUT] Private discovery file and a command from the local rem entry.
[OUTPUT] JSON from the authenticated, running Reminders Connector.
[POS] CLI transport; uses the same API as Volair and Palboo.
[PROTOCOL] Keep connector/AGENTS.md in sync.
"""
from http.client import HTTPConnection
import json
import os
import stat
from urllib.parse import urlsplit

from .backend import ConnectorError, DISCOVERY


def request(method, path, payload=None):
    with DISCOVERY.open('rb') as file:
        metadata = os.fstat(file.fileno())
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077 or not stat.S_ISREG(metadata.st_mode):
            raise ConnectorError(403, '连接器发现文件需要当前用户私有权限')
        raw = file.read(16385)
    if len(raw) > 16384:
        raise ConnectorError(409, '连接器发现文件大小异常')
    service = json.loads(raw)
    address = urlsplit(service.get('url') or f"http://127.0.0.1:{service['port']}")
    if (address.scheme != 'http' or address.hostname not in {'127.0.0.1', 'localhost'}
            or address.username or address.password or address.port != service['port']):
        raise ConnectorError(409, '提醒事项连接器地址无效')
    connection = HTTPConnection(address.hostname, address.port, timeout=55)
    try:
        headers = {'Authorization': 'Bearer ' + service['token'], 'Content-Type': 'application/json'}
        connection.request(method, path, body=json.dumps(payload) if payload is not None else None, headers=headers)
        response = connection.getresponse()
        result = json.load(response)
        if response.status != 200:
            raise ConnectorError(response.status, result.get('error', '提醒事项操作失败'))
        return result
    finally:
        connection.close()
