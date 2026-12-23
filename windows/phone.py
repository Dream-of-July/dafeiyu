"""Native Wi-Fi discovery and the supervisor's only LAN listener."""
from hashlib import sha256
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time


PORT = 8003
LEASE = 100  # Three polls of the worker, and one slow survey does not end it.
PUBLIC = 'public',
_LANS = tuple(map(IPv4Network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
_SURVEY = r"""
$ErrorActionPreference = 'Stop'
$rows = @(
    Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' -and [int]$_.NdisPhysicalMedium -in 1,9 } | ForEach-Object {
        $index = $_.ifIndex
        $config = Get-NetIPConfiguration -InterfaceIndex $index
        $profile = Get-NetConnectionProfile -InterfaceIndex $index
        if ($profile.NetworkCategory -eq 'Public') { return @{public=$true} }
        if ($profile.NetworkCategory -ne 'Private') { return }
        $gateway = @($config.IPv4DefaultGateway.NextHop)[0]
        if (-not $gateway) { return }
        $neighbor = Get-NetNeighbor -InterfaceIndex $index -IPAddress $gateway -ErrorAction SilentlyContinue
        if (-not $neighbor -or $neighbor.State -in 'Unreachable','Incomplete') { return }
        Get-NetIPAddress -InterfaceIndex $index -AddressFamily IPv4 -AddressState Preferred | ForEach-Object {
            @{address=$_.IPAddress; prefix=$_.PrefixLength; name=$profile.Name; gateway=$gateway; mac=$neighbor.LinkLayerAddress}
        }
    }
)
ConvertTo-Json -InputObject $rows -Compress -Depth 2
"""


def valid_network(address, prefix):
    ip = IPv4Address(address)
    if type(prefix) is not int or not 8 <= prefix <= 30:
        raise ValueError('invalid Wi-Fi prefix')
    subnet = IPv4Network((ip, prefix), strict=False)
    if not any(subnet.subnet_of(lan) for lan in _LANS) or ip in (subnet.network_address, subnet.broadcast_address):
        raise ValueError('invalid private Wi-Fi address')
    return subnet


def parse_survey(value):
    rows = json.loads(value)
    if not isinstance(rows, list) or len(rows) > 32:
        return []
    networks = []
    for row in rows:
        try:
            if row.get('public') is True:
                networks.append(PUBLIC)
                continue
            address, prefix = row['address'], row['prefix']
            subnet = valid_network(address, prefix)
            gateway = IPv4Address(row['gateway'])
            mac = row['mac'].replace('-', '').casefold()
            name = row['name']
            if (gateway not in subnet or gateway in (subnet.network_address, subnet.broadcast_address, IPv4Address(address))
                    or not re.fullmatch('[0-9a-f]{12}', mac) or mac in ('000000000000', 'ffffffffffff')
                    or int(mac[:2], 16) & 1 or not isinstance(name, str) or not 0 < len(name) <= 256):
                continue
            identity = sha256(('wifi\0'+name+'\0'+str(gateway)+'\0'+mac).encode()).hexdigest()[:32]
            networks.append((address, prefix, identity))
        except (AttributeError, KeyError, TypeError, ValueError):
            continue
    return networks


def survey():
    """The usable networks, or None when Windows did not answer."""
    shell = Path(os.environ['SystemRoot']) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    try:
        result = subprocess.run([str(shell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
                                 '[Console]::OutputEncoding=[Text.Encoding]::UTF8;'+_SURVEY],
                                capture_output=True, check=True, timeout=5)
        return parse_survey(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


class Coordinator:
    def __init__(self, observe=survey):
        self.observe = observe
        self.lock = threading.Lock()
        self.scanning = threading.Lock()
        self.listener = self.network = None
        self.networks = []
        self.public = False
        self.until = 0

    def _close(self):
        if self.listener is not None:
            self.listener.close()
        self.listener = self.network = None

    def close(self):
        with self.lock:
            self._close()

    def command(self, operation, value):
        if operation == 'look' and value is None:
            with self.scanning:
                rows = self.observe()
                if rows is None:
                    # Not an answer about the network: what is open stays until its lease ends.
                    raise TimeoutError('the Wi-Fi survey failed')
                networks = [row for row in rows if row != PUBLIC]
                with self.lock:
                    self.public = PUBLIC in rows
                    self.networks, self.until = networks, time.monotonic() + LEASE
                    if self.network not in networks:
                        self._close()
                return networks
        if operation == 'public' and value is None:
            return self.public
        if operation == 'close' and value is None:
            self.close()
            return True
        if operation != 'open' or type(value) is not list or len(value) != 3:
            raise ValueError('unknown LAN request')
        network = tuple(value)
        address, prefix, _ = network
        valid_network(address, prefix)
        with self.lock:
            if network not in self.networks or self.until <= time.monotonic():
                raise PermissionError('unobserved Wi-Fi')
            if self.listener is not None and self.network == network:
                return True
            self._close()
            listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                listener.bind((address, PORT))
                listener.listen(32)
                listener.settimeout(.25)
            except OSError:
                listener.close()
                raise
            self.listener, self.network = listener, network
            return True

    def accept(self):
        with self.lock:
            if self.until <= time.monotonic():
                self._close()
            listener, network = self.listener, self.network
        if listener is None:
            return None
        try:
            connection, address = listener.accept()
        except (TimeoutError, ConnectionError):
            return None
        except OSError:
            # A dead listener must not count as open, or 'open' would never replace it.
            with self.lock:
                if listener is self.listener:
                    self._close()
            raise
        with self.lock:
            if (listener is self.listener and self.until > time.monotonic()
                    and IPv4Address(address[0]) in valid_network(*network[:2])):
                return connection
        connection.close()
        return None
