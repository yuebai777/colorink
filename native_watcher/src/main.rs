#![windows_subsystem = "windows"]

use std::collections::HashSet;
use std::os::windows::io::{AsRawHandle, FromRawHandle, OwnedHandle};
use std::path::{Path, PathBuf};
use std::process::{id, Command};
use std::ptr::{null, null_mut};
use windows_sys::Win32::{
    Foundation::*,
    Security::*,
    Storage::FileSystem::{GetDriveTypeW, SYNCHRONIZE},
    System::WindowsProgramming::{DRIVE_FIXED, DRIVE_RAMDISK, DRIVE_REMOVABLE},
    System::{Diagnostics::ToolHelp::*, RemoteDesktop::ProcessIdToSessionId, Threading::*},
};

#[cfg(test)]
mod tests;

type Targets = HashSet<String>;
type Identity = (u32, u64);

fn normalize(input: &str) -> String {
    let path = input.replace('/', r"\");
    path.strip_prefix(r"\\?\").unwrap_or(&path).to_lowercase()
}

fn target_path(input: &str) -> Option<String> {
    let path = normalize(input);
    if !path.as_bytes().first()?.is_ascii_alphabetic()
        || !path.get(1..)?.starts_with(r":\")
        || !path.ends_with(".exe")
        || path[3..].contains(['<', '>', ':', '"', '|', '?', '*'])
        || path.chars().any(char::is_control)
        || path[3..]
            .split('\\')
            .any(|part| part.is_empty() || part.ends_with([' ', '.']))
        || matches!(
            path.rsplit('\\').next()?,
            "colorink.exe" | "colorinkwatcher.exe"
        )
    {
        return None;
    }
    Some(path)
}

#[derive(serde::Deserialize)]
#[serde(rename_all = "camelCase")]
struct StartupSettings {
    open_at_login: bool,
    schema_version: u32,
    drawing_startup_paths: Vec<String>,
}

fn parse_settings(raw: &str) -> Option<Targets> {
    let raw = raw.strip_prefix('\u{feff}').unwrap_or(raw);
    // Serde also accepts positional arrays for structs. Colorink requires an object.
    if !raw.trim_start().starts_with('{') {
        return None;
    }
    let settings: StartupSettings = serde_json::from_str(raw).ok()?;
    if settings.open_at_login || settings.schema_version != 10 {
        return None;
    }
    let targets: Targets = settings
        .drawing_startup_paths
        .iter()
        .map(|path| target_path(path))
        .collect::<Option<_>>()?;
    (!targets.is_empty()).then_some(targets)
}

fn local_drive_type(kind: u32) -> bool {
    matches!(kind, DRIVE_FIXED | DRIVE_REMOVABLE | DRIVE_RAMDISK)
}

#[derive(Debug, PartialEq, Eq)]
enum SettingsRead {
    Ready(Targets),
    Disabled,
    TransientError,
}

fn read_settings_checked(config: &Path) -> SettingsRead {
    let raw = match std::fs::read_to_string(config) {
        Ok(text) => text,
        Err(err) if err.kind() == std::io::ErrorKind::NotFound => return SettingsRead::Disabled,
        Err(_) => return SettingsRead::TransientError,
    };
    let trimmed = raw.strip_prefix('\u{feff}').unwrap_or(&raw).trim();
    if trimmed.is_empty() {
        return SettingsRead::TransientError;
    }
    if serde_json::from_str::<serde_json::Value>(trimmed).is_err() {
        return SettingsRead::TransientError;
    }
    let Some(mut targets) = parse_settings(&raw) else {
        return SettingsRead::Disabled;
    };
    targets.retain(|path| {
        let root = [path.as_bytes()[0] as u16, b':' as u16, b'\\' as u16, 0];
        // Check the drive before probing the file so mapped shares are skipped.
        local_drive_type(unsafe { GetDriveTypeW(root.as_ptr()) }) && Path::new(path).is_file()
    });
    if targets.is_empty() {
        SettingsRead::Disabled
    } else {
        SettingsRead::Ready(targets)
    }
}

fn read_settings(config: &Path) -> Option<Targets> {
    match read_settings_checked(config) {
        SettingsRead::Ready(targets) => Some(targets),
        SettingsRead::Disabled | SettingsRead::TransientError => None,
    }
}

fn main_path(watcher: &Path) -> Option<PathBuf> {
    if !watcher
        .file_name()?
        .eq_ignore_ascii_case("ColorinkWatcher.exe")
    {
        return None;
    }
    let dir = watcher.parent()?;
    let base = if dir.file_name()?.eq_ignore_ascii_case("Colorink.watcher") {
        dir.parent()?
    } else if dir.file_name()?.eq_ignore_ascii_case("watcher")
        && dir.parent()?.file_name()?.eq_ignore_ascii_case("_internal")
    {
        dir.parent()?.parent()?
    } else {
        return None;
    };
    Some(base.join("Colorink.exe"))
}

fn owned(handle: HANDLE) -> Option<OwnedHandle> {
    if handle.is_null() || handle == INVALID_HANDLE_VALUE {
        return None;
    }
    // Only called for fresh handles that must be closed with CloseHandle.
    Some(unsafe { OwnedHandle::from_raw_handle(handle) })
}

fn open_process(pid: u32) -> Option<OwnedHandle> {
    owned(unsafe {
        OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
            0,
            pid,
        )
    })
}

fn process_path(process: &OwnedHandle) -> Option<String> {
    let mut buffer = vec![0u16; 32768];
    let mut len = buffer.len() as u32;
    if unsafe {
        QueryFullProcessImageNameW(process.as_raw_handle(), 0, buffer.as_mut_ptr(), &mut len)
    } == 0
    {
        return None;
    }
    Some(normalize(
        &String::from_utf16(&buffer[..len as usize]).ok()?,
    ))
}

fn created(process: &OwnedHandle) -> Option<u64> {
    let [mut c, mut e, mut k, mut u]: [FILETIME; 4] = unsafe { std::mem::zeroed() };
    if unsafe { GetProcessTimes(process.as_raw_handle(), &mut c, &mut e, &mut k, &mut u) } == 0 {
        return None;
    }
    Some(((c.dwHighDateTime as u64) << 32) | c.dwLowDateTime as u64)
}

#[cfg(test)]
fn process_id(pid: u32) -> Option<Identity> {
    Some((pid, created(&open_process(pid)?)?))
}

fn session(pid: u32) -> Option<u32> {
    let mut number = 0;
    (unsafe { ProcessIdToSessionId(pid, &mut number) } != 0).then_some(number)
}

// TOKEN_USER contains a pointer into its own variably sized, pointer-aligned buffer.
struct TokenUserBuffer(Vec<usize>);
impl TokenUserBuffer {
    fn read(process: HANDLE) -> Option<Self> {
        let mut raw = null_mut();
        if unsafe { OpenProcessToken(process, TOKEN_QUERY, &mut raw) } == 0 {
            return None;
        }
        let token = owned(raw)?;
        let mut size = 0;
        unsafe { GetTokenInformation(token.as_raw_handle(), TokenUser, null_mut(), 0, &mut size) };
        if (size as usize) < size_of::<TOKEN_USER>() {
            return None;
        }
        let mut data = vec![0usize; (size as usize).div_ceil(size_of::<usize>())];
        if unsafe {
            GetTokenInformation(
                token.as_raw_handle(),
                TokenUser,
                data.as_mut_ptr().cast(),
                size,
                &mut size,
            )
        } == 0
        {
            return None;
        }
        Some(Self(data))
    }
    fn sid(&self) -> PSID {
        unsafe { (*self.0.as_ptr().cast::<TOKEN_USER>()).User.Sid }
    }
}

struct User {
    session: u32,
    token: TokenUserBuffer,
}

impl User {
    fn current() -> Option<Self> {
        Some(Self {
            session: session(id())?,
            token: TokenUserBuffer::read(unsafe { GetCurrentProcess() })?,
        })
    }

    fn owns(&self, pid: u32, process: &OwnedHandle) -> Option<()> {
        if self.session != session(pid)? {
            return None;
        }
        let token = TokenUserBuffer::read(process.as_raw_handle())?;
        (unsafe { EqualSid(self.token.sid(), token.sid()) } != 0).then_some(())
    }
}

fn candidate(
    pid: u32,
    user: &User,
    targets: &Targets,
    excluded: &HashSet<Identity>,
) -> Option<OwnedHandle> {
    let process = open_process(pid)?;
    if excluded.contains(&(pid, created(&process)?)) {
        return None;
    }
    user.owns(pid, &process)?;
    if targets.contains(&process_path(&process)?)
        && unsafe { WaitForSingleObject(process.as_raw_handle(), 0) } == WAIT_TIMEOUT
    {
        Some(process)
    } else {
        None
    }
}

fn matching_pids(targets: &Targets) -> Option<Vec<u32>> {
    let snapshot = owned(unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) })?;
    let mut entry: PROCESSENTRY32W = unsafe { std::mem::zeroed() };
    entry.dwSize = size_of::<PROCESSENTRY32W>() as u32;
    if unsafe { Process32FirstW(snapshot.as_raw_handle(), &mut entry) } == 0 {
        return None;
    }
    let mut pids = Vec::new();
    loop {
        let len = entry
            .szExeFile
            .iter()
            .position(|&c| c == 0)
            .unwrap_or(entry.szExeFile.len());
        if let Ok(name) = String::from_utf16(&entry.szExeFile[..len]) {
            let lower = name.to_lowercase();
            if targets
                .iter()
                .any(|t| t.rsplit('\\').next() == Some(&lower))
            {
                pids.push(entry.th32ProcessID);
            }
        }
        if unsafe { Process32NextW(snapshot.as_raw_handle(), &mut entry) } == 0 {
            return (unsafe { GetLastError() } == ERROR_NO_MORE_FILES).then_some(pids);
        }
    }
}

fn snapshot(targets: &Targets) -> Option<HashSet<Identity>> {
    snapshot_pids(&matching_pids(targets)?, session(id())?)
}

fn snapshot_pids(pids: &[u32], current_session: u32) -> Option<HashSet<Identity>> {
    // Never acknowledge a partial handoff. A transient query failure could
    // otherwise cause an existing process to appear new on the next poll.
    // Elevated/protected peers that fail with ERROR_ACCESS_DENIED cannot be
    // launched by candidate() either, so skip them cleanly without aborting
    // the handoff snapshot.
    let mut result = HashSet::new();
    for &pid in pids {
        let mut proc_session = 0;
        if unsafe { ProcessIdToSessionId(pid, &mut proc_session) } == 0 {
            if unsafe { GetLastError() } == ERROR_ACCESS_DENIED {
                continue;
            }
            return None;
        }
        if proc_session != current_session {
            continue;
        }
        let Some(process) = open_process(pid) else {
            if unsafe { GetLastError() } == ERROR_ACCESS_DENIED {
                continue;
            }
            return None;
        };
        let Some(start_time) = created(&process) else {
            if unsafe { GetLastError() } == ERROR_ACCESS_DENIED {
                continue;
            }
            return None;
        };
        result.insert((pid, start_time));
    }
    Some(result)
}

const MAIN_READY: &str = r"Local\ColorinkMainReady_v1";
const STOP: &str = r"Local\ColorinkWatcherStop_v1";

fn mode(args: &[&str]) -> Option<Option<u32>> {
    match args {
        [] => Some(None),
        ["--after-exit", pid] if pid.bytes().all(|x| x.is_ascii_digit()) => {
            let pid = pid.parse::<u32>().ok()?;
            (pid != 0).then_some(Some(pid))
        }
        _ => None,
    }
}

fn wide(name: &str) -> Vec<u16> {
    name.encode_utf16().chain([0]).collect()
}

fn event(name: &str) -> Option<OwnedHandle> {
    owned(unsafe { CreateEventW(null(), 1, 0, wide(name).as_ptr()) })
}

fn signal(name: &str) -> Option<()> {
    let handle = owned(unsafe { OpenEventW(EVENT_MODIFY_STATE, 0, wide(name).as_ptr()) })?;
    (unsafe { SetEvent(handle.as_raw_handle()) } != 0).then_some(())
}

fn signaled(name: &str) -> Option<bool> {
    let name = wide(name);
    let raw = unsafe { OpenEventW(SYNCHRONIZE, 0, name.as_ptr()) };
    if raw.is_null() {
        return (unsafe { GetLastError() } == ERROR_FILE_NOT_FOUND).then_some(false);
    }
    // Do not keep this handle open. The event must disappear when the main app exits.
    let handle = owned(raw)?;
    match unsafe { WaitForSingleObject(handle.as_raw_handle(), 0) } {
        WAIT_OBJECT_0 => Some(true),
        WAIT_TIMEOUT => Some(false),
        _ => None,
    }
}

struct Stops(OwnedHandle, OwnedHandle);
impl Stops {
    fn wait(&self, third: Option<HANDLE>, timeout: u32) -> u32 {
        let handles = [
            self.0.as_raw_handle(),
            self.1.as_raw_handle(),
            third.unwrap_or(null_mut()),
        ];
        unsafe {
            WaitForMultipleObjects(
                if third.is_some() { 3 } else { 2 },
                handles.as_ptr(),
                0,
                timeout,
            )
        }
    }

    fn active(&self) -> bool {
        self.wait(None, 0) == WAIT_TIMEOUT && signaled(MAIN_READY) == Some(false)
    }
}

fn handoff(
    pid: u32,
    main: &Path,
    user: &User,
    targets: &Targets,
    stop: &Stops,
) -> Option<HashSet<Identity>> {
    let parent = open_process(pid)?;
    user.owns(pid, &parent)?;
    if process_path(&parent)? != normalize(main.to_str()?) {
        return None;
    }
    let excluded = snapshot(targets)?;
    if stop.wait(Some(parent.as_raw_handle()), 0) != WAIT_TIMEOUT {
        return None;
    }
    signal(&format!(r"Local\ColorinkWatcherReady_{pid}"))?;
    // The old main-ready event is expected to be signaled until the parent exits.
    (stop.wait(Some(parent.as_raw_handle()), 60000) == WAIT_OBJECT_0 + 2).then_some(excluded)
}

fn launch(main: &Path, stop: &Stops) -> Option<()> {
    let child = Command::new(main)
        .current_dir(main.parent()?)
        .arg("--from-drawing-app")
        .env("PYINSTALLER_RESET_ENVIRONMENT", "1")
        .spawn()
        .ok()?;
    // One attempt only, including a slow onefile extraction or a failed child.
    for _ in 0..480 {
        if signaled(MAIN_READY)? || stop.wait(Some(child.as_raw_handle()), 250) != WAIT_TIMEOUT {
            break;
        }
    }
    Some(())
}

fn run() -> Option<()> {
    let args = std::env::args_os().skip(1).collect::<Vec<_>>();
    let args = args
        .iter()
        .map(|arg| arg.to_str())
        .collect::<Option<Vec<_>>>()?;
    let after = mode(&args)?;
    let name = wide(r"Local\ColorinkWatcher_v1");
    let mutex = unsafe { CreateMutexW(null(), 0, name.as_ptr()) };
    let error = unsafe { GetLastError() };
    let _guard = owned(mutex)?;
    if error == ERROR_ALREADY_EXISTS {
        return None;
    }
    let stop = Stops(event(STOP)?, event(&format!("{}_{}", STOP, id()))?);
    let main = main_path(&std::env::current_exe().ok()?)?;
    if !main.is_file() {
        return None;
    }
    std::env::set_current_dir(main.parent()?).ok()?;
    unsafe { windows_sys::Win32::System::LibraryLoader::SetDllDirectoryW(null()) };
    let config = PathBuf::from(std::env::var_os("APPDATA")?)
        .join("Colorink")
        .join("hotkey-config.json");
    if !config.is_absolute() {
        return None;
    }
    let mut targets = read_settings(&config)?;
    let user = User::current()?;
    let timer = owned(unsafe { CreateWaitableTimerW(null(), 0, null()) })?;
    let excluded = match after {
        Some(pid) => handoff(pid, &main, &user, &targets, &stop)?,
        None => HashSet::new(),
    };
    while stop.active() {
        for pid in matching_pids(&targets).unwrap_or_default() {
            if let Some(process) = candidate(pid, &user, &targets, &excluded) {
                // Re-read consent and keep the same process handle through the last check.
                match read_settings_checked(&config) {
                    SettingsRead::Ready(latest) => {
                        targets = latest;
                        let Some(path) = process_path(&process) else {
                            continue;
                        };
                        if !targets.contains(&path) {
                            // This specific target was removed, but other configured
                            // drawing apps remain enabled — keep watching them.
                            continue;
                        }
                        if stop.active()
                            && unsafe { WaitForSingleObject(process.as_raw_handle(), 0) }
                                == WAIT_TIMEOUT
                        {
                            return launch(&main, &stop);
                        }
                    }
                    SettingsRead::TransientError => {
                        // Config transiently locked or mid-write; skip this tick
                        // instead of killing the resident watcher.
                        continue;
                    }
                    SettingsRead::Disabled => {
                        return None;
                    }
                }
            }
        }
        // An absolute timer fires on resume if the deadline elapsed during sleep.
        let mut time: FILETIME = unsafe { std::mem::zeroed() };
        unsafe {
            windows_sys::Win32::System::SystemInformation::GetSystemTimeAsFileTime(&mut time)
        };
        let due = ((time.dwHighDateTime as i64) << 32) + time.dwLowDateTime as i64 + 20_000_000;
        if unsafe { SetWaitableTimer(timer.as_raw_handle(), &due, 0, None, null(), 0) } == 0 {
            return None;
        }
        match stop.wait(Some(timer.as_raw_handle()), 2000) {
            WAIT_TIMEOUT => (),
            n if n == WAIT_OBJECT_0 + 2 => (),
            _ => break,
        }
    }
    Some(())
}

fn main() {
    let _ = run();
}

#[cfg(test)]
mod audit_tests {
    use super::*;

    #[test]
    fn read_settings_checked_distinguishes_transient_and_disabled() {
        let local = std::env::current_exe().unwrap();
        let config = local.with_extension(format!("audit-test-{}.json", id()));

        // Missing file -> Disabled
        let _ = std::fs::remove_file(&config);
        assert_eq!(read_settings_checked(&config), SettingsRead::Disabled);

        // Truncated/empty/corrupt mid-write -> TransientError
        std::fs::write(&config, "").unwrap();
        assert_eq!(read_settings_checked(&config), SettingsRead::TransientError);
        std::fs::write(&config, "{\"openAtLogin\":false").unwrap();
        assert_eq!(read_settings_checked(&config), SettingsRead::TransientError);

        // Valid JSON with openAtLogin=true -> Disabled
        std::fs::write(
            &config,
            serde_json::json!({
                "openAtLogin": true,
                "schemaVersion": 10,
                "drawingStartupPaths": [local],
            })
            .to_string(),
        )
        .unwrap();
        assert_eq!(read_settings_checked(&config), SettingsRead::Disabled);

        // Valid JSON with existing target -> Ready
        std::fs::write(
            &config,
            serde_json::json!({
                "openAtLogin": false,
                "schemaVersion": 10,
                "drawingStartupPaths": [local],
            })
            .to_string(),
        )
        .unwrap();
        match read_settings_checked(&config) {
            SettingsRead::Ready(targets) => {
                assert!(targets.contains(&normalize(local.to_str().unwrap())));
            }
            other => panic!("expected Ready, got {other:?}"),
        }

        let _ = std::fs::remove_file(&config);
    }
}
