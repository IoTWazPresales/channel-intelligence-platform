"""Bounded, transient evidence of a concurrent Cursor native guard decision.

Windows only. No environment variable, installed config, regex interpretation,
project log, or durable cache can authorize reuse. The consumer verifies a live
guard process and its worker ancestry before trusting the pipe response.
Missing/ambiguous evidence always means run the guard. Never log process argv.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import struct
import sys
import time

VERSION = '2026.11.13-eacade1'
SIZE = 65536
EVENTS = frozenset({'preToolUse', 'postToolUse', 'postToolUseFailure'})
DISCOVERY_SEC = 0.25
RESULT_SEC = 1.0


def same_path(a, b):
    return os.path.normcase(str(Path(a).resolve())) == os.path.normcase(str(Path(b).resolve()))


def fingerprint(root, payload):
    # The worker supplies the SAME native payload to both hook sources. Never
    # translate Bash/Edit/etc to guess a matching native call. Lifecycle events
    # lack a per-call id and deliberately cannot share a decision.
    if payload.get('hook_event_name') not in EVENTS:
        return None
    call = payload.get('tool_use_id')
    if not isinstance(call, str) or not call or len(call) > 256:
        return None
    if not isinstance(payload.get('tool_name'), str) or not isinstance(payload.get('tool_input'), dict):
        return None
    raw = json.dumps([os.path.normcase(str(Path(root).resolve())), payload],
                     sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
    return hashlib.sha256(raw.encode('ascii')).hexdigest()


class Windows:
    """Small read-only process API and named pipes; no subprocesses."""
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w
        self.c, self.w = c, w
        self.k = k = c.WinDLL('kernel32', use_last_error=True)
        self.n = c.WinDLL('ntdll')
        self.s = c.WinDLL('shell32')
        def signature(lib, name, result, *args):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = result, list(args)
        signature(k, 'OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        signature(k, 'CloseHandle', w.BOOL, w.HANDLE)
        signature(k, 'GetProcessTimes', w.BOOL, w.HANDLE, *([c.POINTER(w.FILETIME)] * 4))
        signature(k, 'GetExitCodeProcess', w.BOOL, w.HANDLE, c.POINTER(w.DWORD))
        signature(k, 'QueryFullProcessImageNameW', w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, c.POINTER(w.DWORD))
        signature(self.n, 'NtQueryInformationProcess', w.LONG, w.HANDLE, w.ULONG, c.c_void_p, w.ULONG, c.POINTER(w.ULONG))
        signature(self.s, 'CommandLineToArgvW', c.POINTER(w.LPWSTR), w.LPCWSTR, c.POINTER(c.c_int))
        signature(k, 'LocalFree', w.HANDLE, w.HANDLE)
        signature(self.s, 'SHGetFolderPathW', w.LONG, w.HWND, c.c_int, w.HANDLE, w.DWORD, w.LPWSTR)
        signature(k, 'GetSystemDirectoryW', w.UINT, w.LPWSTR, w.UINT)
        signature(k, 'CreateNamedPipeW', w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD, c.c_void_p)
        signature(k, 'ConnectNamedPipe', w.BOOL, w.HANDLE, c.c_void_p)
        signature(k, 'CreateFileW', w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE)
        signature(k, 'GetNamedPipeServerProcessId', w.BOOL, w.HANDLE, c.POINTER(w.ULONG))
        signature(k, 'PeekNamedPipe', w.BOOL, w.HANDLE, c.c_void_p, w.DWORD, c.c_void_p, c.POINTER(w.DWORD), c.c_void_p)
        signature(k, 'ReadFile', w.BOOL, w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p)
        signature(k, 'WriteFile', w.BOOL, w.HANDLE, c.c_void_p, w.DWORD, c.POINTER(w.DWORD), c.c_void_p)
        buf = c.create_unicode_buffer(32768)
        if self.s.SHGetFolderPathW(None, 26, None, 0, buf):
            raise OSError('AppData unavailable')
        self.worker_dir = Path(buf.value) / 'Cursor/User/globalStorage/anysphere.cursor-agent-worker'
        if not k.GetSystemDirectoryW(buf, len(buf)):
            raise OSError('System directory unavailable')
        system = Path(buf.value)
        self.transports = (system / 'cmd.exe', system / 'WindowsPowerShell/v1.0/powershell.exe',
                           system.parent / 'py.exe')

    def process(self, pid):
        c, w, k = self.c, self.w, self.k
        handle = k.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
        if not handle:
            raise OSError('process unavailable')
        try:
            code = w.DWORD()
            if not k.GetExitCodeProcess(handle, c.byref(code)) or code.value != 259:
                raise OSError('process exited')
            times = [w.FILETIME() for _ in range(4)]
            if not k.GetProcessTimes(handle, *(c.byref(t) for t in times)):
                raise OSError('process times unavailable')
            if times[1].dwHighDateTime or times[1].dwLowDateTime:
                raise OSError('process exited')
            born = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
            image = c.create_unicode_buffer(32768)
            length = w.DWORD(len(image))
            if not k.QueryFullProcessImageNameW(handle, 0, image, c.byref(length)):
                raise OSError('process image unavailable')
            # PROCESS_BASIC_INFORMATION: six pointer-sized fields, last is PPID.
            basic = (c.c_size_t * 6)()
            needed = w.ULONG()
            if self.n.NtQueryInformationProcess(handle, 0, basic, c.sizeof(basic), c.byref(needed)) < 0:
                raise OSError('process ancestry unavailable')
            self.n.NtQueryInformationProcess(handle, 60, None, 0, c.byref(needed))
            if not 0 < needed.value <= 131072:
                raise OSError('process argv unavailable')
            buf = c.create_string_buffer(needed.value)
            if self.n.NtQueryInformationProcess(handle, 60, buf, len(buf), c.byref(needed)) < 0:
                raise OSError('process argv unavailable')
            class UnicodeString(c.Structure):
                _fields_ = [('length', w.USHORT), ('maximum', w.USHORT), ('buffer', c.c_void_p)]
            u = UnicodeString.from_buffer(buf)
            base = c.addressof(buf)
            if u.length % 2 or not base <= u.buffer <= base + len(buf) - u.length:
                raise OSError('invalid process argv')
            command = c.wstring_at(u.buffer, u.length // 2)
            count = c.c_int()
            args = self.s.CommandLineToArgvW(command, c.byref(count))
            if not args:
                raise OSError('process argv unavailable')
            try:
                argv = [args[i] for i in range(count.value)]
            finally:
                k.LocalFree(c.cast(args, w.HANDLE))
            return {'pid': pid, 'born': born, 'parent': basic[5], 'image': image.value, 'argv': argv}
        finally:
            k.CloseHandle(handle)


def worker_identity(api, process, root):
    """Validate this process, not a node.exe somewhere above a Claude session."""
    directory = api.worker_dir
    version = directory / 'agent-cli/.local/share/cursor-agent/versions' / VERSION
    if not same_path(process['image'], version / 'node.exe'):
        return None
    args = process['argv']
    if len(args) < 4 or not same_path(args[1], version / 'index.js'):
        return None
    # Parse only the extension's reviewed CLI grammar. Secret arguments are
    # ignored in memory and are never copied to evidence or error messages.
    values = {}
    words = []
    i = 2
    while i < len(args):
        arg = args[i]
        if arg in {'--api-key', '--endpoint', '--worker-dir', '--name', '--label', '--worker-api-socket'}:
            if i + 1 == len(args):
                return None
            values.setdefault(arg, []).append(args[i + 1])
            i += 2
        elif arg == '--verbose':
            i += 1
        else:
            words.append(arg)
            i += 1
    if words != ['worker', 'start'] or len(values.get('--worker-dir', [])) != 1:
        return None
    if not same_path(values['--worker-dir'][0], root):
        return None
    names = [v[5:] for v in values.get('--label', []) if v.startswith('name=')]
    if len(names) != 1 or not re.fullmatch(r'cursor-agent-worker-[0-9a-f]{10}', names[0]):
        return None
    name = names[0]
    if values.get('--worker-api-socket') != ['\\\\.\\pipe\\' + name]:
        return None
    restart = directory / (name + '.restart.json')
    if restart.stat().st_size > 16384:
        return None
    meta = json.loads(restart.read_text(encoding='utf-8'))
    if meta.get('workerName') != name or len(meta.get('roots', [])) != 1 or not same_path(meta['roots'][0], root):
        return None
    pidfile = directory / f'{name}.{process["pid"]}.pid'
    if pidfile.stat().st_size > 32 or pidfile.read_text().strip() != str(process['pid']):
        return None
    born_unix = process['born'] / 10000000 - 11644473600
    if not 0 <= pidfile.stat().st_mtime - born_unix <= 30:
        return None
    return [process['pid'], process['born'], name]


def calling_worker(api, leaf, root):
    """At most six live, creation-ordered ancestors; arbitrary ancestors forbidden."""
    child = leaf
    seen = {leaf['pid']}
    for _ in range(6):
        parent = api.process(child['parent'])
        if parent['pid'] in seen or parent['born'] > child['born']:
            return None  # reuse/race, not a parent
        seen.add(parent['pid'])
        identity = worker_identity(api, parent, root)
        if identity is not None:
            return identity
        if not any(same_path(parent['image'], path) for path in api.transports):
            return None  # includes real Claude Code, even when launched by Cursor
        child = parent
    return None


def is_guard(process, root):
    if not same_path(process['image'], sys.executable):
        return False
    args = process['argv'][1:]
    while args and args[0] in {'-B', '-u'}:
        args = args[1:]
    if args[:2] == ['-X', 'utf8']:
        args = args[2:]
    guard = Path(root) / '.cursor/hooks/eif_guard.py'
    if len(args) == 1:
        return same_path(args[0], guard)
    # The shipped .cmd executes this exact bootstrap, guard, capture tuple.
    # Never infer identity from a substring in arbitrary Python code. Read the
    # installed launcher as data, and verify its bytes against the same runtime
    # manifest used by the guard before extracting the one bootstrap assignment.
    if len(args) != 4 or args[0] != '-c' or not same_path(args[2], guard):
        return False
    try:
        relative = '.cursor/hooks/eif_guard.cmd'
        raw = (Path(root) / relative).read_bytes()
        manifest = json.loads((Path(root) / '.cursor/eif-runtime-manifest.json').read_text(encoding='utf-8'))
        if hashlib.sha256(raw).hexdigest() != manifest['files'].get(relative):
            return False
        prefix = 'set "EIF_BOOT='
        lines = [line for line in raw.decode('ascii').splitlines() if line.startswith(prefix)]
        if len(lines) != 1 or not lines[0].endswith('"') or args[1] != lines[0][len(prefix):-1]:
            return False
        capture = Path(args[3])
        return (capture.is_absolute() and capture.name == 'response.json'
                and re.fullmatch(r'[0-9]+-[0-9]+-[0-9]+', capture.parent.name) is not None
                and same_path(capture.parent.parent, Path(root) / '.eif/runtime/hook-launcher'))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


class Channel:
    """OS-authenticated native producer; no files or persistent cache.

    Only the pipe's server PID is evidence, never a PID asserted in JSON.
    The producer is nonblocking; the consumer reads only available bytes.
    Buffers and acknowledgement waits are bounded.
    """
    def __init__(self, api, name, create=False):
        self.api, self.handle = api, None
        self.header = None
        k, c = api.k, api.c
        if create:
            # DUPLEX | FIRST_PIPE_INSTANCE, BYTE | NOWAIT | REJECT_REMOTE_CLIENTS
            self.handle = k.CreateNamedPipeW(name, 0x80003, 1 | 8, 1, SIZE, SIZE, 0, None)
        else:
            self.handle = k.CreateFileW(name, 0xC0000000, 0, None, 3, 0, None)
        if self.handle in (None, c.c_void_p(-1).value):
            self.handle = None
            raise OSError(c.get_last_error(), 'no native decision channel')
        if create:
            # NOWAIT returns PIPE_LISTENING; a later CreateFile connects.
            k.ConnectNamedPipe(self.handle, None)

    def close(self):
        if self.handle:
            self.api.k.CloseHandle(self.handle)
            self.handle = None

    def server(self):
        pid = self.api.w.ULONG()
        if not self.api.k.GetNamedPipeServerProcessId(self.handle, self.api.c.byref(pid)):
            raise OSError('pipe server unavailable')
        return self.api.process(pid.value)

    def publish(self, decision):
        try:
            # A fresh consumer challenge prevents an earlier response from
            # authorizing a later connection, even for an identical payload.
            deadline = time.monotonic() + 0.1
            challenge = None
            while time.monotonic() < deadline:
                try:
                    challenge = self.read()
                except OSError:
                    pass  # the adapter may still be connecting
                if challenge is not None:
                    break
                time.sleep(0.005)
            if (not isinstance(challenge, dict) or set(challenge) != {'nonce'}
                    or not isinstance(challenge['nonce'], str)
                    or re.fullmatch(r'[0-9a-f]{64}', challenge['nonce']) is None):
                return
            # A partial/unconnected write cannot authorize reuse. The write
            # itself is nonblocking; only the bounded acknowledgement waits.
            self.send({'header': self.header, 'nonce': challenge['nonce'], 'decision': decision})
            # Keep unread bytes alive until the consumer acknowledges them.
            # Never hold native completion for more than 100 ms.
            while time.monotonic() < deadline:
                available = self.api.w.DWORD()
                if not self.api.k.PeekNamedPipe(self.handle, None, 0, None, self.api.c.byref(available), None):
                    break
                if available.value:
                    break
                time.sleep(0.005)
        except Exception:
            pass

    def send(self, value):
        raw = json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode('ascii')
        if len(raw) > SIZE - 4:
            raise ValueError('oversized message')
        raw = struct.pack('<I', len(raw)) + raw
        count = self.api.w.DWORD()
        if not self.api.k.WriteFile(self.handle, raw, len(raw), self.api.c.byref(count), None) or count.value != len(raw):
            raise OSError('incomplete message write')

    def acknowledge(self):
        count = self.api.w.DWORD()
        self.api.k.WriteFile(self.handle, b'1', 1, self.api.c.byref(count), None)

    def read(self):
        available = self.api.w.DWORD()
        if not self.api.k.PeekNamedPipe(self.handle, None, 0, None, self.api.c.byref(available), None):
            raise OSError('native producer disconnected')
        if available.value < 4:
            return None
        if available.value > SIZE:
            raise ValueError('oversized response')
        raw = self.api.c.create_string_buffer(available.value)
        count = self.api.w.DWORD()
        if not self.api.k.ReadFile(self.handle, raw, len(raw), self.api.c.byref(count), None):
            raise OSError('native response unavailable')
        data = raw.raw[:count.value]
        if len(data) < 4 or struct.unpack('<I', data[:4])[0] != len(data) - 4:
            raise ValueError('incomplete response')
        return json.loads(data[4:])


def channel_name(worker, digest):
    key = hashlib.sha256(json.dumps([worker, digest], separators=(',', ':')).encode()).hexdigest()
    return r'\\.\pipe\EIF-native-call-' + key


def begin(root, payload):
    """Called only by the native guard after runtime integrity verification."""
    channel = None
    try:
        digest = fingerprint(root, payload)
        if os.name != 'nt' or digest is None:
            return None
        api = Windows()
        leaf = api.process(os.getpid())
        worker = calling_worker(api, leaf, root)
        if worker is None or not is_guard(leaf, root):
            return None
        channel = Channel(api, channel_name(worker, digest), create=True)
        channel.header = {'pid': leaf['pid'], 'born': leaf['born'], 'worker': worker, 'digest': digest}
        return channel
    except Exception:
        if channel is not None:
            channel.close()
        return None


def receive(root, payload):
    """Return an actual native decision or None. Maximum wait: 1.25 seconds."""
    channel = None
    try:
        digest = fingerprint(root, payload)
        if os.name != 'nt' or digest is None:
            return None
        api = Windows()
        leaf = api.process(os.getpid())
        worker = calling_worker(api, leaf, root)
        if worker is None:
            return None
        deadline = time.monotonic() + DISCOVERY_SEC
        while True:
            try:
                channel = Channel(api, channel_name(worker, digest))
                break
            except OSError as exc:
                if exc.errno not in (2, 231):
                    return None
                if time.monotonic() >= deadline:
                    return None
                time.sleep(0.01)
        peer = channel.server()
        if not is_guard(peer, root) or calling_worker(api, peer, root) != worker:
            return None
        expected = {'pid': peer['pid'], 'born': peer['born'], 'worker': worker, 'digest': digest}
        nonce = secrets.token_hex(32)
        channel.send({'nonce': nonce})
        deadline = time.monotonic() + RESULT_SEC
        while time.monotonic() < deadline:
            response = channel.read()
            if response is not None:
                if (isinstance(response, dict) and response.get('header') == expected
                        and response.get('nonce') == nonce):
                    result = response.get('decision')
                    # A buffered response from an exited/replaced process or a
                    # read completed after the deadline is not usable evidence.
                    live = channel.server()
                    if (isinstance(result, dict) and live == peer
                            and time.monotonic() < deadline):
                        channel.acknowledge()
                        return result
                return None
            time.sleep(0.01)
        return None
    except Exception:
        return None
    finally:
        if channel is not None:
            channel.close()
