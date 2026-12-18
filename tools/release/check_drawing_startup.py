"""Exercise the built watcher on Windows with disposable programs and settings.

No HKCU writes, GUI startup, or interaction with a live drawing application.
Run after building native_watcher in release mode.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

import psutil
import pywintypes
import win32api
import win32con
import win32event

ROOT = Path(__file__).resolve().parents[2]
WATCHER = ROOT / "native_watcher/target/release/ColorinkWatcher.exe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watcher", type=Path, default=WATCHER)
    parser.add_argument("--measure", action="store_true")
    parser.add_argument("--existing-sai", action="store_true",
                        help="Also check a running SAI2 without activating or changing it.")
    args = parser.parse_args()
    for event in (r"Local\ColorinkMainReady_v1", r"Local\ColorinkWatcherStop_v1"):
        try:
            win32event.OpenEvent(win32con.SYNCHRONIZE, False, event)
        except pywintypes.error as exc:
            if exc.winerror != 2:
                raise
        else:
            raise SystemExit("Another instance is active. Probe skipped.")
    with tempfile.TemporaryDirectory(prefix="Colorink 验证 ") as folder, ExitStack() as stack:
        root = Path(folder)
        watcher = root / "_internal/watcher/ColorinkWatcher.exe"
        watcher.parent.mkdir(parents=True)
        shutil.copyfile(args.watcher, watcher)
        # A onefile parent supplies its extraction directory as the DLL search
        # path. The helper outlives it and must not keep that directory in use.
        import pefile
        with pefile.PE(str(watcher)) as exe:
            imports = [item.dll.lower() for item in exe.DIRECTORY_ENTRY_IMPORT]
            assert not any(name.startswith(b"vcruntime") for name in imports), (
                "Watcher may lock the onefile runtime. Build with +crt-static."
            )
        profile = root / "profile"
        settings = profile / "Colorink/hotkey-config.json"
        settings.parent.mkdir(parents=True)
        env = dict(os.environ, APPDATA=str(profile))
        target = root / "chosen/sai2.exe"
        other = root / "other/sai2.exe"
        for path in (target, other):
            path.parent.mkdir()
            shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32/ping.exe", path)

        # The substitute main records its launch arguments and signals readiness.
        source = root / "probe.rs"
        source.write_text(r'''
use std::{env, fs, thread, time::Duration};
#[link(name = "kernel32")]
extern "system" {
    fn CreateEventW(sa: usize, manual: i32, init: i32, name: *const u16) -> usize;
}
fn main() {
    if env::args().nth(1).as_deref() == Some("--idle") {
        thread::sleep(Duration::from_secs(30));
        return;
    }
    let dest = env::current_exe().unwrap().with_extension("started");
    let name: Vec<u16> = r"Local\ColorinkMainReady_v1".encode_utf16().chain(Some(0)).collect();
    let _h = unsafe { CreateEventW(0, 1, 1, name.as_ptr()) };
    fs::write(dest, env::args().skip(1).collect::<Vec<_>>().join(" ")).unwrap();
    thread::sleep(Duration::from_millis(1500));
}
''', encoding="utf-8")
        subprocess.run(["rustc", str(source), "-o", str(root / "Colorink.exe")],
                       cwd=root, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
        marker = root / "Colorink.started"

        def run(*args):
            child = subprocess.Popen(args, cwd=root, env=env, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            stack.callback(child.wait)
            stack.callback(child.terminate)
            return child

        def draw(path):
            return run(path, "-t", "127.0.0.1")

        def check_launch(proc):
            proc.wait(timeout=12)
            assert marker.read_text() == "--from-drawing-app"
            marker.unlink()
            time.sleep(1.7)

        cfg = {"schemaVersion": 10, "openAtLogin": False, "drawingStartupPaths": [str(target)]}
        settings.write_text(json.dumps(cfg), encoding="utf-8")
        proc = run(watcher)
        if args.measure:
            ps = psutil.Process(proc.pid)
            print(f"{len(psutil.pids())} processes, {psutil.cpu_count()} logical CPUs")
            base = ps.cpu_times()
            initial = time.monotonic()
            peak = private = 0
            for i in range(60):
                time.sleep(10)
                assert proc.poll() is None
                peak = max(peak, ps.memory_info().peak_wset)
                private = max(private, ps.memory_full_info().uss)
                if i % 6 == 5:
                    now = ps.cpu_times()
                    elapsed = time.monotonic() - initial
                    pct = 100 * (now.user + now.system - base.user - base.system) / elapsed
                    print(f"Elapsed {elapsed:.1f}s, peak WS {peak / 2**20:.2f} MiB, "
                          f"sampled peak USS {private / 2**20:.2f} MiB, "
                          f"CPU {pct:.3f}% of one logical CPU, {pct / psutil.cpu_count():.4f}% overall")
        wrong = draw(other)
        time.sleep(2.5)
        assert wrong.poll() is None and proc.poll() is None and not marker.exists()
        start = time.monotonic()
        first = draw(target)
        check_launch(proc)
        print(f"Cold trigger, wrong path ignored: {time.monotonic()-start-1.7:.2f}s")
        check_launch(run(watcher))
        print("Existing target detected")

        # Wait mode must ignore existing target instances until a new one starts.
        parent = run(root / "Colorink.exe", "--idle")
        ready = win32event.CreateEvent(None, True, False, fr"Local\ColorinkWatcherReady_{parent.pid}")
        proc = run(watcher, "--after-exit", str(parent.pid))
        assert win32event.WaitForSingleObject(ready, 5000) == win32event.WAIT_OBJECT_0
        parent.terminate()
        parent.wait()
        time.sleep(2.5)
        assert first.poll() is None and proc.poll() is None and not marker.exists()
        second = draw(target)
        check_launch(proc)
        print("Hand-off ignored existing instance, accepted new one")
        for child in (first, second):
            child.terminate()
            child.wait()
        proc = run(watcher)
        time.sleep(.5)
        hand = win32event.CreateEvent(None, True, True, r"Local\ColorinkMainReady_v1")
        proc.wait(timeout=5)
        assert not marker.exists()
        win32api.CloseHandle(hand)
        print("Manual startup stopped the watcher")
        if args.existing_sai:
            sys.path.insert(0, str(ROOT))
            from core.drawing_targets import running_targets, validate_target
            selected = [validate_target(p) for p in running_targets() if Path(p).name.lower() == "sai2.exe"]
            if not selected:
                raise SystemExit("No visible SAI2 found.")
            settings.write_text(json.dumps({**cfg, "drawingStartupPaths": selected}), encoding="utf-8")
            check_launch(run(watcher))
            print("Existing SAI2 triggered substitute Colorink")
            settings.write_text(json.dumps(cfg), encoding="utf-8")
        if args.measure:
            for i in range(10):
                proc = run(watcher)
                time.sleep(.3 + .17 * i)
                start = time.monotonic()
                child = draw(target)
                check_launch(proc)
                print(f"Trial {i+1}: {time.monotonic()-start-1.7:.2f}s")
                child.terminate()
                child.wait()


if __name__ == "__main__":
    main()
