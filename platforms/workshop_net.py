"""Public IPv4 targets for the workshop TCP relay. Return a numeric peer only."""
import ipaddress
import re
import socket

_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_SPECIAL = tuple(map(ipaddress.ip_network, (
    '0.0.0.0/8', '100.64.0.0/10', '192.0.0.0/24', '192.88.99.0/24',
    '168.63.129.16/32', '224.0.0.0/3')))


def target(host, port, blocked=(), *, local=()):
    if type(port) is not int or port not in (80, 443) or type(host) is not str:
        raise PermissionError
    host = host.lower()
    if not 1 <= len(host) <= 253 or host in blocked:
        raise PermissionError
    try:
        addresses = [ipaddress.IPv4Address(host)]
    except ValueError:
        labels = host.split('.')
        if (len(labels) < 2 or not labels[-1].isalpha()
                or not all(_LABEL.fullmatch(x) for x in labels)
                or labels[-1] in ('local', 'localhost', 'internal', 'lan', 'home', 'arpa', 'onion')):
            raise PermissionError
        rows = socket.getaddrinfo(host + '.', port, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        if any(row[:3] != (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) for row in rows):
            raise PermissionError
        addresses = [ipaddress.IPv4Address(row[4][0]) for row in rows]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or str(ip) in blocked or any(ip in net for net in (*_SPECIAL, *local))
                            for ip in addresses):
        raise PermissionError
    return str(addresses[0]), port
