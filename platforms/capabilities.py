"""Deployment policy. Runtime markers belong to Studio, OS services to the host."""
from __future__ import annotations

from dataclasses import dataclass, replace
import sys
from typing import Protocol

from . import image_codecs, macos, native
from luo import outside


class Setup(Protocol):
    def save_connection(self, fd, draft, data: bytes, guard) -> None: ...
    def connect(self, port, timeout): ...
    def allow_port(self) -> None: ...
    def publish(self, home, fd, files, guard) -> None: ...
    def restart(self) -> None: ...


class Update(Protocol):
    channels: bool
    def check(self, beta: bool = False) -> dict: ...
    def install(self, version: str, beta: bool = False) -> dict: ...
    def state(self) -> dict: ...


@dataclass(frozen=True)
class Capabilities:
    setup: Setup | None
    update: Update | None
    workshop: bool
    self_update: bool
    file_read: bool
    video_frames: int  # Upper bound, before decoder and time limits.
    animation: bool
    sticker_look: bool
    short_side: bool
    supervisor_binding: bool = False


BROKER_UPDATE = macos.Updates()
MACOS = Capabilities(setup=macos.Setup(), update=BROKER_UPDATE, workshop=True, self_update=True,
                     file_read=True, video_frames=36, animation=True, sticker_look=True, short_side=True)
# Bind the two services only after the Windows supervisor's startup handshake.
WINDOWS = Capabilities(setup=None, update=None, workshop=False, self_update=False,
                       file_read=False, video_frames=36, animation=True, sticker_look=True, short_side=True,
                       supervisor_binding=True)
_WINDOWS_LEGACY = replace(WINDOWS, video_frames=3, animation=False, sticker_look=False, short_side=False)
DOCKER = Capabilities(setup=None, update=None, workshop=False, self_update=False,
                      file_read=False, video_frames=3, animation=True, sticker_look=False, short_side=False)


# A Linux process or a legacy edition marker alone has no private Docker services.
def activate_docker(port, isolated, files=False, *, workshop=False, self_update=False):
    global DOCKER
    from . import linux
    enabled = bool(isolated and files and workshop)
    DOCKER = replace(DOCKER, workshop=enabled, self_update=enabled and bool(self_update),
                     setup=linux.Setup(port) if port else None, update=linux.Updates(),
                     file_read=isolated and files, video_frames=36 if isolated else 3,
                     short_side=isolated, sticker_look=isolated)


_STANDALONE_MAC = replace(MACOS, setup=None, update=None, file_read=False)


def _windows():
    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is None:
        return _WINDOWS_LEGACY
    profile = WINDOWS if getattr(broker, 'sheets', False) else _WINDOWS_LEGACY
    ready = callable(getattr(broker, 'workshop_channel', None))
    return replace(profile, setup=getattr(broker, 'setup', None), update=getattr(broker, 'updates', None),
                   workshop=ready, file_read=ready,
                   self_update=ready and getattr(broker, 'patch_service', None) is not None)


def windows_host():
    return sys.platform == 'win32'


def bili_text(app):
    # macOS and Docker already use the public reader's direct HTTPS transport.
    if not windows_host() and runtime(app) is None:
        return True
    broker = getattr(native, 'network_broker', lambda: None)()
    return bool(getattr(broker, 'bili_text', False))


def standalone_mac():
    return sys.platform == 'darwin' and not outside.enabled()


def host():
    if sys.platform == 'darwin':
        return MACOS if outside.enabled() else _STANDALONE_MAC
    return _windows() if windows_host() else DOCKER


def media():
    profile = host()
    if not native.IMAGE_TOOLS:
        return replace(profile, video_frames=0, animation=False, sticker_look=False, short_side=False)
    return profile


def decoder():
    return getattr(native, 'decode_media', None)


def runtime(app):
    return getattr(app, 'native_runtime', None)


def for_app(app):
    if runtime(app) is not None:
        return _windows()
    if getattr(app, 'edition', None) is not None:
        return DOCKER
    # Unmarked development/test Studios have always opened the workshop on every OS.
    profile = host()
    return profile if profile.workshop else replace(profile, workshop=True, self_update=True, supervisor_binding=False)


def edition_name(app):
    if runtime(app) is not None:
        return 'Windows'
    edition = getattr(app, 'edition', None)
    return edition[0] if edition is not None else None


def limits(app):
    if runtime(app) is None:
        edition = getattr(app, 'edition', None)
        if edition and edition[0] == 'Docker':
            unavailable = [item for item in edition[1] if item not in ('工具工坊', '自我更新')]
            if not DOCKER.workshop:
                unavailable.append('工具工坊')
            if not DOCKER.self_update:
                unavailable.append('自我更新')
            return edition[0], unavailable
        return edition
    profile = _windows()
    unavailable = ([] if profile.workshop else ['工具工坊']) + ([] if profile.self_update else ['自我更新'])
    if native.IMAGE_TOOLS:
        decode = decoder()
        formats = list(image_codecs.missing(decode)) if decode is not None else list(image_codecs.ALL_LABELS)
        media = formats + ([] if profile.animation else ['动图多帧预览'])
    else:
        media = ['特殊图片格式', '视频画面']
    return 'Windows', unavailable + ([] if app.phones else ['手机访问']) + media


def local_gateway(app):
    return runtime(app) is None and app.plan and (outside.enabled() or app.home.name == 'data-live')
