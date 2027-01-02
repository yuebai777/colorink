"""Early Windows single-instance gate. Deliberately independent of Qt and the UI.

The owning thread holds a mutex until exit. A separate manual-reset event
publishes the message-only window; only a positive WM_COPYDATA reply is delivery.
"""
import ctypes as c
from ctypes import wintypes as w

_KERNEL = c.WinDLL('kernel32', use_last_error=True)
_USER = c.WinDLL('user32', use_last_error=True)
_WM_COPYDATA = 0x004A
_TAG = 0x43494E31  # CIN1: UTF-8 strings separated and terminated by NUL
_MESSAGE = -3
_MAX_PACKET = 3 * 32768  # largest UTF-8 expansion of a Windows command line
_PROC = c.WINFUNCTYPE(c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class _Packet(c.Structure):
    _fields_ = [('tag', c.c_size_t), ('size', w.DWORD), ('data', c.c_void_p)]


def _api(fn, result, *args):
    fn.argtypes = args
    fn.restype = result
    return fn


_mutex = _api(_KERNEL.CreateMutexW, w.HANDLE, c.c_void_p, w.BOOL, w.LPCWSTR)
_release = _api(_KERNEL.ReleaseMutex, w.BOOL, w.HANDLE)
_close = _api(_KERNEL.CloseHandle, w.BOOL, w.HANDLE)
_wait = _api(_KERNEL.WaitForSingleObject, w.DWORD, w.HANDLE, w.DWORD)
_find = _api(_USER.FindWindowExW, w.HWND, w.HWND, w.HWND, w.LPCWSTR, w.LPCWSTR)
_event = _api(_KERNEL.CreateEventW, w.HANDLE, c.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR)
_set = _api(_KERNEL.SetEvent, w.BOOL, w.HANDLE)
_reset = _api(_KERNEL.ResetEvent, w.BOOL, w.HANDLE)
_wait_many = _api(_KERNEL.WaitForMultipleObjects, w.DWORD, w.DWORD, c.POINTER(w.HANDLE), w.BOOL, w.DWORD)
_send = _api(_USER.SendMessageTimeoutW, c.c_ssize_t, w.HWND, w.UINT, w.WPARAM, c.c_void_p,
             w.UINT, w.UINT, c.POINTER(c.c_size_t))
_WAIT_ABANDONED = 0x80
_EXITING = 2
_IPC_MS = 3000
_valid = _api(_USER.IsWindow, w.BOOL, w.HWND)
_messages = _api(_USER.MsgWaitForMultipleObjects, w.DWORD, w.DWORD, c.POINTER(w.HANDLE),
                 w.BOOL, w.DWORD, w.DWORD)
_peek = _api(_USER.PeekMessageW, w.BOOL, c.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)


def encode(argv):
    if not argv or not argv[0] or any('\0' in arg for arg in argv):
        raise ValueError('Invalid argv')
    data = ('\0'.join(argv) + '\0').encode('utf8')
    if len(data) > _MAX_PACKET:
        raise ValueError('Oversized argv')
    return data


def decode(data):
    if not 1 < len(data) <= _MAX_PACKET or not data.endswith(b'\0') or data[0] == 0:
        return None
    try:
        return data[:-1].decode('utf8').split('\0')
    except UnicodeError:
        return None


class Primary:
    def __init__(self, handle, ready, name):
        import threading
        self.handle = handle
        self.ready = ready
        self.pending = []
        self._receive = None
        self._guard = threading.Lock()
        self._published = threading.Event()
        self._paused = True
        self._stop = _event(None, True, False, None)
        if not self._stop:
            raise c.WinError(c.get_last_error())
        self.hwnd = None
        self._thread = threading.Thread(target=self._listen, args=(name,), daemon=True, name='Instance')
        self._thread.start()
        try:
            if not self._published.wait(_IPC_MS / 1000):
                raise TimeoutError('Activation endpoint initialization timed out')
            self.cancel_exit()
        except Exception:
            self._shutdown()
            raise

    def bind(self, receive):
        """Only bind a thread-safe callback, e.g. a queued Qt signal's emit."""
        with self._guard:
            self._receive = receive
            for argv in self.pending:
                receive(argv)
            self.pending.clear()

    def _listen(self, name):
        try:
            create = _api(_USER.CreateWindowExW, w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                          c.c_int, c.c_int, c.c_int, c.c_int, w.HWND, w.HMENU, w.HINSTANCE, c.c_void_p)
            subclass = _api(_USER.SetWindowLongPtrW if c.sizeof(w.HWND) == 8 else _USER.SetWindowLongW,
                            _PROC, w.HWND, c.c_int, _PROC)
            destroy = _api(_USER.DestroyWindow, w.BOOL, w.HWND)
            forward = _api(_USER.CallWindowProcW, c.c_ssize_t, _PROC, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
            hwnd = create(0, 'STATIC', name, 0, 0, 0, 0, 0, _MESSAGE, None, None, None)
            if not hwnd:
                return

            @_PROC
            def dispatch(hwnd, message, wp, lp):
                if message == _WM_COPYDATA:
                    if not lp:
                        return 0
                    packet = _Packet.from_address(lp)
                    if packet.tag != _TAG or not packet.data or not 1 < packet.size <= _MAX_PACKET:
                        return 0
                    argv = decode(c.string_at(packet.data, packet.size))
                    if argv is None:
                        return 0
                    with self._guard:
                        if self._paused:
                            return _EXITING
                        receive = self._receive
                        if receive is None:
                            self.pending.append(argv)
                    if receive is not None:
                        receive(argv)
                    return 1
                if message == 0x10:  # WM_CLOSE is not a shutdown capability.
                    return 0
                return forward(original, hwnd, message, wp, lp)

            original = subclass(hwnd, -4, dispatch)
            if not original:
                destroy(hwnd)
                return
            self.hwnd = hwnd
        finally:
            self._published.set()
        stop = (w.HANDLE * 1)(self._stop)
        msg = w.MSG()
        try:
            # The kernel event is independent of the HWND and queue capacity.
            while _messages(1, stop, False, 0xffffffff, 0x04ff) == 1:  # QS_ALLINPUT
                while _peek(c.byref(msg), None, 0, 0, 1):  # PM_REMOVE
                    if msg.message == 0x12 or _wait(self._stop, 0) == 0:
                        return
                    _USER.DispatchMessageW(c.byref(msg))
        finally:
            with self._guard:
                self._paused = True
                _reset(self.ready)
                self.hwnd = None
            destroy(hwnd)

    def begin_exit(self):
        with self._guard:
            self._paused = True
            if not _reset(self.ready):
                raise c.WinError(c.get_last_error())

    def cancel_exit(self):
        with self._guard:
            if (not self._thread.is_alive() or not self.hwnd or not _valid(self.hwnd)
                    or _wait(self._stop, 0) != 258):
                raise OSError('Activation endpoint unavailable')
            if not _set(self.ready):
                raise c.WinError(c.get_last_error())
            self._paused = False

    def _shutdown(self):
        if not _set(self._stop):
            raise c.WinError(c.get_last_error())
        self._thread.join(_IPC_MS / 1000)
        if self._thread.is_alive():
            raise TimeoutError('Activation listener did not stop')
        _close(self._stop)

    def close(self):
        if self.handle:
            self.begin_exit()
            self._shutdown()
            _release(self.handle)
            _close(self.ready)
            _close(self.handle)
            self.handle = None


def _deliver(hwnd, argv):
    data = encode(argv)
    buf = c.create_string_buffer(data)
    packet = _Packet(_TAG, len(data), c.addressof(buf))
    pid = w.DWORD()
    _api(_USER.GetWindowThreadProcessId, w.DWORD, w.HWND, c.POINTER(w.DWORD))(hwnd, c.byref(pid))
    if pid.value:
        _USER.AllowSetForegroundWindow(pid)
    reply = c.c_size_t()
    c.set_last_error(0)
    # SMTO_BLOCK | SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT
    if not _send(hwnd, _WM_COPYDATA, 0, c.byref(packet), 0x23, _IPC_MS, c.byref(reply)):
        error = c.get_last_error()
        if error == 5:
            raise PermissionError('Activation denied by Windows (UIPI)')
        if error in (0, 1460):
            raise TimeoutError('Activation endpoint unresponsive')
        raise c.WinError(error)
    if reply.value not in (1, _EXITING):
        raise OSError('Activation rejected by primary')
    return reply.value


def acquire(key, argv, *, activate=True):
    name = 'Local\\' + key + '_wake'
    handle = _mutex(None, False, name)
    if not handle:
        raise c.WinError(c.get_last_error())
    ready = _event(None, True, False, name + '_ready')
    owned = False
    try:
        if not ready:
            raise c.WinError(c.get_last_error())
        handles = (w.HANDLE * 2)(handle, ready)
        stale = None
        while True:
            status = _wait_many(2, handles, False, 15000)
            if status in (0, _WAIT_ABANDONED):
                _reset(ready)
                try:
                    primary = Primary(handle, ready, name)
                    owned = True
                    return primary
                finally:
                    if not owned:
                        _release(handle)
            if status == 258:
                raise TimeoutError('Primary did not publish or release ownership')
            if status != 1:
                raise c.WinError(c.get_last_error())
            if not activate:
                return None
            hwnd = _find(_MESSAGE, None, 'STATIC', name)
            if not hwnd:
                if _wait(ready, 0) == 258:
                    continue  # Exit began between publication and lookup.
                raise OSError('Published activation endpoint missing')
            if hwnd == stale:
                raise OSError('Activation endpoint did not change after invalidation')
            try:
                if _deliver(hwnd, argv) == 1:
                    return None
            except OSError as exc:
                # Only an invalid HWND proves non-delivery. A timeout may have
                # executed the command and must never be replayed.
                if getattr(exc, 'winerror', None) != 1400:
                    raise
                stale = hwnd
                continue
            # An exiting listener has already reset ready. Wait for ownership
            # or publication by its successor (or cancellation of the exit).
    finally:
        if not owned:
            if ready:
                _close(ready)
            _close(handle)
