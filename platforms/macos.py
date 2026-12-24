"""macOS platform services. Seatbelt remains managed by mac/fence.py."""
from pathlib import Path
import hashlib
import ipaddress
import os
import re
import subprocess

from .base import (
    directory, directory_info, enforce_private, enforce_private_path, lock_exclusive, open_file,
    prepare_database, private_directory, private_file, private_mkdir, private_path, private_permissions,
    private_stat, replace, terminate_group, unlink,
)


IMAGE_TOOLS = True

_REAL_GIT = ("/Library/Developer/CommandLineTools/usr/bin/git",
             "/Applications/Xcode.app/Contents/Developer/usr/bin/git")


def git_executable():
    import shutil

    return next((path for path in _REAL_GIT if os.access(path, os.X_OK)), None) \
        or shutil.which('git', path='/usr/bin:/bin:/opt/homebrew/bin:/usr/local/bin')


def data_home():
    return Path.home() / 'Library/Application Support/ALuo/data-live'


def fenced():
    import pwd

    try:
        try:
            home = pwd.getpwuid(os.getuid()).pw_dir
        except (KeyError, OSError):
            home = Path.home()
        with os.scandir(home):
            return False
    except PermissionError:
        return True
    except (OSError, KeyError):
        return False


def image_command(kind, *args, folder, timeout):
    executable = {'still': '/usr/bin/sips', 'frames': '/usr/bin/osascript'}[kind]
    return subprocess.run([executable, *args], check=True, timeout=timeout, capture_output=True,
                          env={'PATH': '/usr/bin:/bin', 'HOME': folder, 'TMPDIR': folder})


_ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C'}
_PRIVATE = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))

def _run(*args, data=b'', seconds=3):
    return subprocess.run(args, input=data, capture_output=True, timeout=seconds, check=True,
                          env=_ENV).stdout.decode('utf8')


_SCUTIL = '/usr/sbin/scutil'
_SERVICE = r'State:/Network/Service/[\w.-]+/IPv4'


def network(*, run=_run, cancelled=lambda: False, rank=lambda ip, identity: ()):
    """(address, prefix length, identity of the network), or None without a usable one.

    The router's hardware address tells one network from another. macOS hides the neighbour
    table (arp, netstat) from programs without the Local Network permission and answers as if it
    were empty, but the network signature it keeps for itself can be read."""
    try:
        if cancelled():
            return None
        index = run(_SCUTIL, data=b'show State:/Network/Global/IPv4\nlist State:/Network/Service/[^/]+/IPv4\nquit\n')
        names = re.findall(rf'^\s*subKey \[\d+\] = ({_SERVICE})$', index, re.M)
        primary = re.search(r'^  PrimaryInterface : (\S+)$', index, re.M)
        if not names or cancelled():
            return None
        shown = run(_SCUTIL, data=''.join(f'show {n}\n' for n in names).encode()+b'quit\n')
        found = []
        for block in re.findall(r'^<dictionary> \{\n(.*?)^\}', shown, re.M | re.S):
            value = lambda key: (re.search(rf'^  {key} : (?:<array> \{{\n    0 : )?(\S+)$', block, re.M) or ('', ''))[1]
            port = value('InterfaceName')
            if not re.fullmatch('en[0-9]+', port):
                continue  # A tunnel is not the Wi-Fi, even when everything is sent through it.
            try:
                ip, gateway = ipaddress.IPv4Address(value('Addresses')), ipaddress.IPv4Address(value('Router'))
                subnet = ipaddress.IPv4Network((ip, value('SubnetMasks')), strict=False)
            except ValueError:
                continue
            if any(ip in block for block in _PRIVATE):
                mac, identity = value('ARPResolvedHardwareAddress').lower(), ''
                if (re.fullmatch('(?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2}', mac)
                        and value('ARPResolvedIPAddress') == str(gateway)):
                    canonical = ':'.join(part.zfill(2) for part in mac.split(':'))
                    identity = hashlib.sha256(f'{gateway} {canonical}'.encode()).hexdigest()[:32]
                found.append((rank(str(ip), identity), not primary or port != primary[1], int(port[2:]),
                              str(ip), subnet.prefixlen, identity))
        return min(found)[3:] if found else None
    except Exception:
        return None
