//! Runs Tailscale's service and the Video Bridge server only while the Claude desktop app is running.
//! Claude up: start the "Tailscale" service, close the tray app (tailscale-ipn.exe), start the server with no window.
//! Claude gone: stop the server, then the service. Waits on process handles (no CPU), polls every 2 s only while
//! Claude is closed. The server's output goes to server.log beside this exe (the previous run's in server.log.1).
//!
//! Options:
//!   --repo <folder>   the Video Bridge repo (default: VIDEO_BRIDGE_REPO, else the first folder above this exe
//!                     that has .venv\Scripts\python.exe). Without one, only Tailscale is started and stopped.
//!   --watch <exe>     watch another program instead of claude.exe (for testing, e.g. notepad.exe).
#![windows_subsystem = "windows"]

use std::{
    fs::{self, File},
    os::windows::{io::AsRawHandle, process::CommandExt},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    ptr::null,
    thread::sleep,
    time::Duration,
};
use windows_sys::Win32::{
    Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS, HANDLE, INVALID_HANDLE_VALUE},
    System::{
        Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, Thread32First, Thread32Next, PROCESSENTRY32W,
            TH32CS_SNAPPROCESS, TH32CS_SNAPTHREAD, THREADENTRY32,
        },
        JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation, SetInformationJobObject,
            TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        ProcessStatus::EmptyWorkingSet,
        Services::*,
        Threading::{
            CreateMutexW, GetCurrentProcess, OpenProcess, OpenThread, ResumeThread, TerminateProcess,
            WaitForMultipleObjects, WaitForSingleObject, CREATE_NO_WINDOW, CREATE_SUSPENDED, INFINITE,
            PROCESS_SYNCHRONIZE, PROCESS_TERMINATE, THREAD_SUSPEND_RESUME,
        },
    },
};

const VENV_PYTHON: &str = r".venv\Scripts\python.exe";
/// Wait before starting the server again if it exits by itself while Claude is open.
const RESTART_AFTER: Duration = Duration::from_secs(60);

struct Config { watch: String, testing: bool, repo: Option<PathBuf>, log: PathBuf }

fn config() -> Config {
    let (mut repo, mut watch) = (None, None);
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--repo" => repo = args.next().map(PathBuf::from),
            "--watch" => watch = args.next(),
            _ if !a.starts_with("--") => watch = Some(a), // older form: the exe name alone
            _ => {}
        }
    }
    let exe_dir = std::env::current_exe().ok().and_then(|p| p.parent().map(Path::to_path_buf)).unwrap_or_default();
    let repo = repo
        .or_else(|| std::env::var_os("VIDEO_BRIDGE_REPO").map(PathBuf::from))
        .or_else(|| exe_dir.ancestors().find(|d| d.join(VENV_PYTHON).exists()).map(Path::to_path_buf))
        .filter(|r| r.join(VENV_PYTHON).exists());
    Config { testing: watch.is_some(), watch: watch.unwrap_or_else(|| "claude.exe".into()), repo, log: exe_dir.join("server.log") }
}

fn w(s: &str) -> Vec<u16> { s.encode_utf16().chain(Some(0)).collect() }

/// PIDs of processes whose exe name equals `name` (case-insensitive).
fn find(name: &str) -> Vec<u32> {
    let mut out = Vec::new();
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE { return out; }
        let mut e: PROCESSENTRY32W = std::mem::zeroed();
        e.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = Process32FirstW(snap, &mut e);
        while ok != 0 {
            let len = e.szExeFile.iter().position(|&c| c == 0).unwrap_or(0);
            if String::from_utf16_lossy(&e.szExeFile[..len]).eq_ignore_ascii_case(name) { out.push(e.th32ProcessID); }
            ok = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    out
}

/// true = start the service, false = stop it. Quietly does nothing if it can't.
fn service(run: bool) {
    unsafe {
        let scm = OpenSCManagerW(null(), null(), SC_MANAGER_CONNECT);
        if scm.is_null() { return; }
        let svc = OpenServiceW(scm, w("Tailscale").as_ptr(), SERVICE_START | SERVICE_STOP | SERVICE_QUERY_STATUS);
        if !svc.is_null() {
            let mut st: SERVICE_STATUS = std::mem::zeroed();
            if QueryServiceStatus(svc, &mut st) != 0 {
                if run && st.dwCurrentState == SERVICE_STOPPED { StartServiceW(svc, 0, null()); }
                if !run && st.dwCurrentState == SERVICE_RUNNING { ControlService(svc, SERVICE_CONTROL_STOP, &mut st); }
            }
            CloseServiceHandle(svc);
        }
        CloseServiceHandle(scm);
    }
}

fn close_tray() {
    for pid in find("tailscale-ipn.exe") {
        unsafe { let h = OpenProcess(PROCESS_TERMINATE, 0, pid); if !h.is_null() { TerminateProcess(h, 0); CloseHandle(h); } }
    }
}

fn trim() { unsafe { EmptyWorkingSet(GetCurrentProcess()); } }

/// The Video Bridge server. The venv's python.exe is a launcher that starts the real Python as its child, so both
/// go in a job object: closing the job ends the whole tree, also if this watcher itself is killed.
struct Server { child: Child, job: HANDLE }

impl Drop for Server {
    fn drop(&mut self) {
        unsafe {
            if !self.job.is_null() { TerminateJobObject(self.job, 0); CloseHandle(self.job); }
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// Resume every thread of a process started suspended.
fn resume(pid: u32) {
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        if snap == INVALID_HANDLE_VALUE { return; }
        let mut t: THREADENTRY32 = std::mem::zeroed();
        t.dwSize = std::mem::size_of::<THREADENTRY32>() as u32;
        let mut ok = Thread32First(snap, &mut t);
        while ok != 0 {
            if t.th32OwnerProcessID == pid {
                let h = OpenThread(THREAD_SUSPEND_RESUME, 0, t.th32ThreadID);
                if !h.is_null() { ResumeThread(h); CloseHandle(h); }
            }
            ok = Thread32Next(snap, &mut t);
        }
        CloseHandle(snap);
    }
}

/// Start the server with no window. Started suspended so it is in the job before it can start its own child.
fn start_server(cfg: &Config) -> Option<Server> {
    let repo = cfg.repo.as_ref()?;
    let _ = fs::rename(&cfg.log, cfg.log.with_extension("log.1"));
    let out = File::create(&cfg.log).ok()?;
    let err = out.try_clone().ok()?;
    let child = Command::new(repo.join(VENV_PYTHON))
        .args(["-m", "video_bridge.remote"])
        .current_dir(repo)
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(out)
        .stderr(err)
        .creation_flags(CREATE_NO_WINDOW | CREATE_SUSPENDED)
        .spawn()
        .ok()?;
    unsafe {
        let job = CreateJobObjectW(null(), null());
        if !job.is_null() {
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                &info as *const _ as *const _,
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            AssignProcessToJobObject(job, child.as_raw_handle() as HANDLE);
        }
        resume(child.id());
        Some(Server { child, job })
    }
}

fn main() {
    let cfg = config();
    unsafe {
        CreateMutexW(null(), 1, w(if cfg.testing { "Local\\TailscaleClaudeWatcherTest" } else { "Local\\TailscaleClaudeWatcher" }).as_ptr());
        if GetLastError() == ERROR_ALREADY_EXISTS { return; }
    }
    let mut misses = 0u8;
    let mut server: Option<Server> = None;
    loop {
        let claude = find(&cfg.watch);
        if let Some(&pid) = claude.first() {
            misses = 0;
            service(true);
            if server.is_none() { server = start_server(&cfg); }
            sleep(Duration::from_secs(3));
            close_tray();
            trim();
            unsafe {
                let h = OpenProcess(PROCESS_SYNCHRONIZE, 0, pid);
                if h.is_null() { sleep(Duration::from_secs(2)); continue; }
                match &server {
                    Some(s) => {
                        let handles = [h, s.child.as_raw_handle() as HANDLE];
                        // 0 = this Claude process ended; 1 = the server exited by itself.
                        if WaitForMultipleObjects(2, handles.as_ptr(), 0, INFINITE) == 1 {
                            server = None;
                            sleep(RESTART_AFTER);
                        }
                    }
                    None => { WaitForSingleObject(h, INFINITE); }
                }
                CloseHandle(h);
            }
        } else {
            misses += 1;
            if misses == 2 { server = None; service(false); close_tray(); trim(); }
            sleep(Duration::from_secs(2));
        }
    }
}
