"""Opt-in latency tracing. No clocks, log files or Qt imports when disabled."""
import os

ENABLED = os.environ.get('COLORINK_PERF_TRACE') == '1'

if ENABLED:
    import atexit
    import threading
    from time import perf_counter_ns as now

    _events = []
    _origin = int(os.environ.get('COLORINK_PERF_ORIGIN', '0')) or now()
    _main = threading.main_thread().ident

    def mark(name, start=None, **fields):
        end = now()
        _events.append(dict(event=name, t_ms=(end - _origin) / 1e6,
                            ms=(end - (start or _origin)) / 1e6,
                            ui=threading.get_ident() == _main, **fields))

    @atexit.register
    def flush():
        import json
        path = os.environ.get('COLORINK_PERF_TRACE_FILE') or os.path.join(
            os.environ['APPDATA'], 'Colorink', 'perf-trace.jsonl')
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, 'a', encoding='utf8') as log:
                for event in _events:
                    log.write(json.dumps(event, ensure_ascii=False) + '\n')
        except OSError:
            return  # A failed diagnostic log must never prevent shutdown.
        _events.clear()

    def instrument(cls, names):
        if cls.__name__ in ('MainWindow', 'SettingsWindow', 'WorkspaceEditor'):
            watch(cls)
        def wrap(fn, name):
            def timed(self, *args, **kwargs):
                start = now()
                try:
                    return fn(self, *args, **kwargs)
                finally:
                    if name == '_set_tree':
                        mark('set_tree', start, host=id(self), parked=len(self._parked_frames))
                    else:
                        mark(cls.__name__ + '.' + name, start)
            return timed
        for name in names.split():
            setattr(cls, name, wrap(getattr(cls, name), name))

    def watch(cls):
        from PyQt6.QtCore import QEvent, QTimer
        original = cls.event
        name = cls.__name__

        def event(self, ev):
            kind = ev.type()
            if kind == QEvent.Type.Paint and not getattr(self, '_perf_painted', False):
                self._perf_painted = True
                mark(name + '.paint')
                QTimer.singleShot(0, lambda: mark(name + '.dispatch'))
            elif kind == QEvent.Type.Hide:
                self._perf_painted = False
            return original(self, ev)
        cls.event = event
