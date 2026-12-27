"""Length-prefixed frames on a single local socket, never the Studio control pipe."""
import json


def packet(peer, body, limit):
    if not 0 <= len(body) <= limit:
        raise ValueError('oversized workshop frame')
    peer.sendall(len(body).to_bytes(4, 'big') + body)


def unpack(peer, limit):
    def read(size):
        data = bytearray()
        while len(data) < size:
            block = peer.recv(min(65536, size-len(data)))
            if not block:
                raise ConnectionError('workshop channel closed')
            data.extend(block)
        return bytes(data)
    size = int.from_bytes(read(4), 'big')
    if size > limit:
        raise ValueError('oversized workshop frame')
    return read(size)


def send(peer, value, limit=4 << 20):
    packet(peer, json.dumps(value, ensure_ascii=False).encode('utf8', 'replace'), limit)


def receive(peer, limit=4 << 20):
    return json.loads(unpack(peer, limit))
