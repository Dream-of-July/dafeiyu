"""Linux shares the POSIX file layer. A Linux sandbox is not enabled here."""
from pathlib import Path
import os

from .base import (
    directory, directory_info, enforce_private, enforce_private_path, lock_exclusive, open_file,
    prepare_database, private_directory, private_file, private_mkdir, private_path, private_permissions,
    private_stat, replace, terminate_group, unlink,
)
from .macos import network


def data_home():
    root = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    return root / 'dafeiyu/data-live'


def fenced():
    return False


def image_command(kind, *args, folder, timeout):
    raise OSError('Native image conversion is not configured')
