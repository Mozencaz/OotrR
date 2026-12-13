"""The emulators the application recognises among the running processes (for the game
closed checks and the live tracker). ``tracker/live_memory.py`` reads their memory.
"""
import os
from pathlib import PureWindowsPath

from oot_rando.pc_port import KNOWN_EXES, is_port_process


EMULATOR_EXES = {
    'lichii.exe',
    'ryuchii.exe',
    'eden.exe',
    'yuzu.exe',
    'suyu.exe',
    'citron.exe',
    'sudachi.exe',
    'ryujinx.exe',
    'ryujinx.ava.exe',
    'ryubing.exe',
}


EXTRA_EMULATORS_KEY = 'extra_emulators'   # gui_state.json: executables the player added (Setup page)


def parse_exe_names(text):
    """Executable names from a free list (commas, semicolons or lines): lower case, '.exe' added."""
    names = set()
    for part in text.replace(';', ',').replace('\n', ',').split(','):
        name = PureWindowsPath(part.strip().strip('"')).name.lower()
        if name:
            names.add(name if name.endswith('.exe') else name + '.exe')
    return names


_extra_emulators = None   # set by the application; None: read once from its saved state


def set_extra_emulators(text):
    """Executables the player listed (Setup page), used by the next process scan."""
    global _extra_emulators  # noqa: PLW0603  (one process-wide setting, written by the GUI)
    _extra_emulators = parse_exe_names(text or '')


def emulator_exes():
    """Known yuzu-family executables plus the ones the player listed in the application."""
    if _extra_emulators is None:
        import json
        from oot_rando.paths import state_dir
        try:
            extra = json.loads((state_dir() / 'gui_state.json').read_text(encoding='utf-8')).get(EXTRA_EMULATORS_KEY)
        except (OSError, ValueError, AttributeError):
            extra = ''
        set_extra_emulators(extra if isinstance(extra, str) else '')
    return EMULATOR_EXES | _extra_emulators


def plain_name(name):
    """Executable name without folder and '.exe', lower case: 'ryuchii.exe' matches the Linux 'ryuchii'."""
    name = PureWindowsPath(str(name).strip().strip('"')).name.lower()
    return name[:-4] if name.endswith('.exe') else name


class GameRunning(ValueError):
    """The game or an emulator runs: it would overwrite the save from memory."""


def running_game(processes=None):
    """Exe name of a running game (PC port or emulator), or None.

    ``processes``: image paths of the running processes (default: the system's)."""
    if processes is None:
        processes = process_images()
    names = set(KNOWN_EXES) | emulator_exes()
    for image in processes:
        # Windows and POSIX separators alike (a Windows image path read on Linux too).
        name = image.replace('\\', '/').rsplit('/', 1)[-1].lower()
        if name in names or is_port_process(image):
            return name
    return None


def process_images():
    """Image path (or bare name) of every process visible to this user (Windows only)."""
    if os.name != 'nt':
        return []
    import ctypes
    from ctypes import wintypes
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    psapi.EnumProcesses.argtypes = [
        ctypes.POINTER(wintypes.DWORD),
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    psapi.EnumProcesses.restype = wintypes.BOOL
    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    array = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(array, ctypes.sizeof(array), ctypes.byref(needed)):
        raise RuntimeError('Cannot list the running programs.')
    images = []
    for pid in array[:needed.value // 4]:
        handle = k32.OpenProcess(0x1000, False, wintypes.DWORD(int(pid)))   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        h = wintypes.HANDLE(handle)
        try:
            size = wintypes.DWORD(520)
            buffer = ctypes.create_unicode_buffer(size.value)
            if k32.QueryFullProcessImageNameW(h, 0, buffer, ctypes.byref(size)):
                images.append(buffer.value)
        finally:
            k32.CloseHandle(h)
    return images
