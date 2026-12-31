"""Run a noninteractive test executable on a unique Windows desktop."""
import ast
import ctypes as ct
from ctypes import wintypes as win
from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid


if sys.platform != "win32":
    raise SystemExit("This queue requires Windows. Use an isolated test session on other systems.")

import msvcrt
from functools import cache


@cache
def user_settings():
    # Redirected test homes must never change the queue or select a project's policy.
    profile = ct.create_unicode_buffer(260)
    result = ct.windll.shell32.SHGetFolderPathW(None, 0x28, None, 0, profile)  # CSIDL_PROFILE
    if result != 0 or not profile.value:
        raise SystemExit("Cannot locate the Windows user profile. No test ran.")
    home = Path(profile.value) / ".agents"
    try:
        policy = json.loads((home / "browser-policy/windows.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if (os.environ.get("BROWSER_USE_REQUIRE_QUEUE") == "1"
                or Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")).is_file()):
            raise SystemExit("Required browser policy is unavailable. No test ran.")
        policy = {}
    return home, policy


def queue_only():
    marker = user_settings()[1].get("playwright_marker")
    return marker and Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")) == Path(marker)


# Keep finite tests on the bundled shell even when a desktop is isolated.
CHROME = re.compile(r"(?:chrome(?:-beta|-dev|-canary)?|chromium)(?:\.exe)?", re.I)
CHOICE = re.compile(
    r"""(?ix)(?<![\w-])["'\x60]?(?:channel|browserChannel|executable_?path)["'\x60]?"""
    r"""\s*[:=]\s*(?:[ru]{0,2})?["'\x60]([^"'\x60\r\n]+)["'\x60]"""
)
FULL_PATH = re.compile(
    r"""(?:^|[/\\"'\x60])(?:Google[/\\]+Chrome(?: Beta| Dev| SxS)?[/\\]+Application"""
    r"""|chrome-win(?:64)?)[/\\]+chrome\.exe(?=$|["'\x60\s])""", re.I
)
# Only inspect explicit sibling files. Never resolve packages or walk a project.
SIBLING = re.compile(
    r"""(?:\bfrom\s*|\b(?:require|import)\s*\(\s*)["']\./([\w.-]+\.(?:[cm]?[jt]s|[jt]sx))["']"""
)
SCRIPTS = (".py", ".pyw", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".mts", ".cts")


def full_chrome(value):
    return CHROME.fullmatch(value.strip("\"'\x60")) or FULL_PATH.search(value)


def check_browser(exe, args):
    def reject():
        raise SystemExit("Full Chrome or Chromium is disabled for tests. Use Playwright's "
                         "bundled headless shell for compatible tests. Stop if full Chrome is required.")

    def check_text(text, python=False):
        guarded = False
        path_option = None
        if python:
            try:
                tree = ast.parse(text)
                normalized = ast.unparse(tree)
            except (ValueError, SyntaxError, RecursionError):
                pass  # Keep conservative text checks for incomplete scripts.
            else:
                # Ignore comments. Require direct imports and calls, not a guard in a string.
                text = normalized
                nodes = list(ast.walk(tree))
                helpers = {n.func.id for n in nodes if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
                imports = {a.name for n in nodes if isinstance(n, ast.ImportFrom)
                           and n.module == "guarded_context" for a in n.names if not a.asname}
                guarded = {"require_private_desktop", "guarded_context", "verify_simulation"} <= (helpers & imports)
                # Reading the property is harmless. Check values passed as launch options.
                # A local named executable_path can also hold a diagnostic value.
                # Keep aliases under scrutiny when the script sets an option or builds a config.
                path_option = any(
                    (isinstance(n, ast.keyword) and n.arg in ("executable_path", None))
                    or (isinstance(n, ast.Constant) and n.value == "executable_path")
                    or (isinstance(n, ast.Attribute) and n.attr == "executable_path"
                        and isinstance(n.ctx, ast.Store))
                    for n in nodes
                )
                for node in nodes:
                    if isinstance(node, ast.keyword) and node.arg in ("channel", "executable_path"):
                        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                            if full_chrome(node.value.value) or CHROME.fullmatch(os.path.basename(node.value.value)):
                                reject()
                        if any(isinstance(n, ast.Attribute) and n.attr == "executable_path"
                               for n in ast.walk(node.value)):
                            reject()

        # Direct test runners only. A page may also request lock inside an imported game.
        if re.search(r"\b(?:pointerLockElement|requestPointerLock|requestFullscreen)\b", text) and (
                re.search(r"\b(?:connectOverCDP|connect_over_cdp)\s*\(", text)
                or (re.search(r"\b(?:launch|launchPersistentContext|launch_persistent_context)\s*\(", text)
                    and re.search(r"\.(?:evaluate|click|goto)\s*\(", text)
                    and not (guarded if python else re.search(r"\bguardedContext\s*\(", text)))):
            raise SystemExit("Unsafe input test. Use guardedContext() (Node) or guarded_context() with "
                             "require_private_desktop() and verify_simulation() (Python) "
                             "on an owned Headless Shell before navigation. Run: python -I -B "
                             f'"{Path(__file__).absolute()}" node.exe test.mjs. Never attach for this test.')
        if any(full_chrome(m[1]) for m in CHOICE.finditer(text)):
            reject()
        if ("--remote-debugging-port" in text and FULL_PATH.search(text)
                and re.search(r"\bBun\.spawn(?:Sync)?\s*\(", text)):
            raise SystemExit("This CDP runner can start full Chrome and attach to another desktop. "
                             "Use a private Playwright Headless Shell and a page owned by this run.")
        # Include property assignments and JS shorthand options, exclude property reads.
        option = r"""\bexecutable_?path["'\x60]?\s*[:=](?!=)|(?<![\w.])executablePath\s*[,}]"""
        if path_option is None:
            path_option = re.search(option, text, re.I)
        if path_option and (
            FULL_PATH.search(text) or re.search(r"\bchromium\.executable_?path\b", text, re.I)
        ):
            reject()

    def inspect(path):
        with open(path, "rb") as source:
            text = source.read(1024 * 1024).decode("utf-8", errors="replace")
        check_text(text, str(path).lower().endswith((".py", ".pyw")))
        return text

    if CHROME.fullmatch(os.path.basename(exe)):
        reject()
    checked = set()
    for i, arg in enumerate(args):
        flag, sep, value = arg.partition("=")
        if flag.lower() in ("--channel", "--browser-channel", "--browser", "--executable-path"):
            if not sep and i + 1 < len(args):
                value = args[i + 1]
            # --browser=chromium selects the engine, channel=chromium selects full Chromium.
            if (flag.lower() != "--browser" or value.lower() != "chromium") and full_chrome(value):
                reject()
        if not arg.lower().endswith(SCRIPTS) or not os.path.isfile(arg):
            check_text(arg, i > 0 and args[i - 1] == "-c" and os.path.basename(exe).lower().startswith("python"))
            continue
        text = inspect(arg)
        if arg.lower().endswith((".py", ".pyw")):
            continue
        for name in SIBLING.findall(text):
            path = os.path.join(os.path.dirname(arg), name)
            if path in checked or not os.path.isfile(path) or os.path.islink(path):
                continue
            if len(checked) == 16:
                print("Additional imports need manual browser verification.", file=sys.stderr)
                break
            checked.add(path)
            inspect(path)


class StartupInfo(ct.Structure):
    _fields_ = [
        ("cb", win.DWORD), ("reserved", win.LPWSTR), ("desktop", win.LPWSTR),
        ("title", win.LPWSTR), ("position_size_and_counts", win.DWORD * 7),
        ("flags", win.DWORD), ("show", win.WORD), ("reserved_size", win.WORD),
        ("reserved_ptr", win.LPVOID), ("stdin", win.HANDLE),
        ("stdout", win.HANDLE), ("stderr", win.HANDLE),
    ]


class ProcessInfo(ct.Structure):
    _fields_ = [
        ("process", win.HANDLE), ("thread", win.HANDLE),
        ("pid", win.DWORD), ("tid", win.DWORD),
    ]


class ExtendedStartup(ct.Structure):
    _fields_ = [("info", StartupInfo), ("attributes", win.LPVOID)]


class JobLimits(ct.Structure):
    # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    _fields_ = [
        ("time_limits", ct.c_int64 * 2), ("flags", win.DWORD),
        ("working_sets", ct.c_size_t * 2), ("active_limit", win.DWORD),
        ("affinity", ct.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD),
        ("io_counters", ct.c_uint64 * 6), ("memory_limits_and_peaks", ct.c_size_t * 4),
    ]


def runner_startup(kernel, stack):
    """Bind the runner at creation, before it can start a detached child."""
    kernel.CreateJobObjectW.restype = win.HANDLE
    job = win.HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ct.WinError(ct.get_last_error())
    stack.callback(kernel.CloseHandle, job)
    limits = JobLimits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel.SetInformationJobObject(job, 9, ct.byref(limits), ct.sizeof(limits)):
        raise ct.WinError(ct.get_last_error())

    size = ct.c_size_t()
    kernel.InitializeProcThreadAttributeList(None, 1, 0, ct.byref(size))
    attributes = ct.create_string_buffer(size.value)
    if not kernel.InitializeProcThreadAttributeList(attributes, 1, 0, ct.byref(size)):
        raise ct.WinError(ct.get_last_error())
    stack.callback(kernel.DeleteProcThreadAttributeList, attributes)
    if not kernel.UpdateProcThreadAttribute(attributes, 0, 0x2000D, ct.byref(job),
                                            ct.sizeof(job), None, None):  # PROC_THREAD_ATTRIBUTE_JOB_LIST
        raise ct.WinError(ct.get_last_error())
    startup = ExtendedStartup(attributes=ct.addressof(attributes))
    startup.info.cb = ct.sizeof(startup)
    return startup


def queue_settings():
    home, host = user_settings()
    if "queue_file" in host:
        config = home / host["queue_file"]
        try:
            return json.loads(config.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise SystemExit("Required browser queue is unavailable. No test ran.") from None
    if os.environ.get("BROWSER_USE_REQUIRE_QUEUE") == "1":
        raise SystemExit("Required browser queue is unavailable. No test ran.")
    folder = home / "browser-queue"
    folder.mkdir(parents=True, exist_ok=True)
    return {"directory": str(folder), "slots": 1}


def load_sample():
    """Native cumulative idle/total ticks and available physical/commit bytes."""
    idle, kernel, user = ct.c_ulonglong(), ct.c_ulonglong(), ct.c_ulonglong()
    memory = (ct.c_ulonglong * 8)()  # MEMORYSTATUSEX: length/load, total/free RAM, total/free commit
    memory[0] = ct.sizeof(memory)
    api = ct.windll.kernel32
    if (api.GetSystemTimes(ct.byref(idle), ct.byref(kernel), ct.byref(user))
            and api.GlobalMemoryStatusEx(ct.byref(memory))):
        return idle.value, kernel.value + user.value, min(memory[2], memory[4])


class Headroom:
    """Only the first eligible waiter samples. Require a new window for each extra slot."""
    def __init__(self):
        self.previous = None
        self.turns = None
        self.limits = user_settings()[1].get("extra_slot")

    def ready(self, turns):
        if self.turns != turns:
            self.previous = None
            self.turns = turns
        now = time.monotonic()
        previous, self.previous = self.previous, load_sample()
        if not self.limits or not self.previous or self.previous[2] < self.limits["free_gib"] * 1024**3:
            self.previous = None
            return False
        if previous:
            idle = self.previous[0] - previous[0]
            total = self.previous[1] - previous[1]
            if 0 < total and total * self.limits["idle_fraction"] < idle <= total and now - self.last <= 2.5:
                self.last = now
                return now - self.since >= self.limits["sample_seconds"]
        self.last = self.since = now
        return False


def log_timing(folder, row):
    # Serialize only after releasing tickets. A log failure must not change the test result.
    try:
        with (folder / "timings.lock").open("a+b") as lock:
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            day = time.strftime("%Y-%m-%d", time.gmtime())
            path = folder / f"timings-{day}.jsonl"
            with path.open("a", encoding="ascii") as log:
                log.write(json.dumps(row, separators=(",", ":")) + "\n")
            cutoff = time.strftime("%Y-%m-%d", time.gmtime(time.time() - 6 * 86400))
            for old in folder.glob("timings-????-??-??.jsonl"):
                match = re.fullmatch(r"timings-(\d{4}-\d\d-\d\d)\.jsonl", old.name)
                if match and match[1] < cutoff and not old.is_symlink() and old.is_file():
                    old.unlink()
    except OSError:
        print("Browser queue: cannot maintain timing log.", file=sys.stderr)


@contextmanager
def measure_turn(folder, enabled):
    start = time.monotonic()
    row = {"start_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "result": "interrupted",
           "collisions": 0, "advanced": False, "ready_seconds": 0}
    try:
        yield row
    finally:
        if enabled:
            end = time.monotonic()
            admitted = row.pop("admitted", end)
            queued = row.pop("ready_seconds")
            row.update(resource_ms=round(max(0, admitted - start - queued) * 1000),
                       queue_ms=round(queued * 1000), run_ms=round((end - admitted) * 1000))
            if "runner_ms" in row:
                row["cleanup_ms"] = max(0, row["run_ms"] - row["setup_ms"] - row["runner_ms"])
            if row.get("quick") and row["result"] == "finished":
                row["quick_overrun"] = end - admitted > 30
            log_timing(folder, row)


@contextmanager
def allocator(folder):
    with (folder / "order.lock").open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        yield


def temporary_ticket(stack, path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_TEMPORARY)
    stack.callback(os.close, fd)
    return fd


def resource_ticket(stack, folder, resource):
    prefix = "resource-" + uuid.uuid5(uuid.NAMESPACE_URL, resource.casefold()).hex + "-"
    pattern = re.compile(prefix + r"([0-9]+)\.wait")

    def numbers():
        return [int(m[1]) for f in os.listdir(folder) if (m := pattern.fullmatch(f))]

    with allocator(folder):
        number = max(numbers(), default=0) + 1
        fd = temporary_ticket(stack, folder / f"{prefix}{number}.wait")
        os.set_inheritable(fd, True)
    return lambda: any(other < number for other in numbers())


def ready_order(names, folder, reserve):
    # Monotonic nanoseconds are shared across processes on Windows. Sort by readiness,
    # then let an older arrival in second place advance once. Protect the displaced head.
    ready = sorted((int(m[1]), int(m[2])) for name in names
                   if (m := re.fullmatch(r"(\d+)-(\d+)\.ready", name)))
    if reserve and len(ready) > 1 and ready[1][1] < ready[0][1]:
        try:
            protected = (folder / "next.lock").read_text(encoding="ascii")
        except FileNotFoundError:
            protected = ""
        if protected != str(ready[0][1]):
            return ready[1], ready[0][1]
    return ready[0], None


def cpu_percent(before, after):
    if before and after:
        idle, total = after[0] - before[0], after[1] - before[1]
        if 0 < total and 0 <= idle <= total:
            return 100 * (total - idle) / total


def observe_admission(stack, folder, names, arrival, row):
    """Observe an already committed admission. Never wait, reorder or allocate here."""
    event = row["adaptive_shadow"]
    now = time.perf_counter_ns()
    age = (now - arrival) // 1_000_000
    current = load_sample()
    if not current:
        return
    # Publish outside the allocator. Missing or racing samples stay unknown.
    number = row["ticket"]
    temporary_ticket(stack, folder / f"{number}-{now}-{current[0]}-{current[1]}.cpu")
    if row["extra"] or row["rank"] not in (3, 4):
        event["decision"] = "extra" if row["extra"] else "base"
        return
    if age >= 3000:
        event["decision"] = "aged"
        return
    for name in names:
        match = re.fullmatch(rf"{number - 1}-(\d{{1,20}})-(\d{{1,20}})-(\d{{1,20}})\.cpu", name)
        if not match:
            continue
        stamp, idle, total = map(int, match.groups())
        gap = (now - stamp) // 1_000_000
        if gap < 0:
            return
        event["gap_ms"] = gap
        if gap >= 3000:
            event["decision"] = "spaced"
            return
        cpu = cpu_percent((idle, total), current)
        if gap < 250 or cpu is None:
            return
        spacing = 3000 if cpu >= 95 else 1000 if cpu >= 85 else 0
        delay = min(3000 - age, max(0, spacing - gap))
        event.update(before_pct=round(cpu, 2), delay_ms=delay,
                     decision="delay" if delay else "clear")
        return


def shadow_sample():
    try:
        return load_sample()
    except OSError:
        return None


def wait_for_runner(kernel, process, row):
    """Sample the host during the first three seconds of the existing child wait."""
    event = row.get("adaptive_shadow")
    if event is not None:
        start = time.perf_counter()
        before = shadow_sample()
        status = kernel.WaitForSingleObject(process, 3000)
        if status not in (0, 258):  # WAIT_OBJECT_0 or WAIT_TIMEOUT
            return status
        cpu = cpu_percent(before, shadow_sample())
        elapsed = round((time.perf_counter() - start) * 1000)
        if cpu is not None and 250 <= elapsed <= 3500:
            event.update(startup_pct=round(cpu, 2), startup_ms=elapsed)
        if status == 0:
            return status
    return kernel.WaitForSingleObject(process, 0xFFFFFFFF)


def observe_quick(row, names, key, folder):
    """Describe one dispatch after its real winner is fixed. Never allocate a turn here."""
    hints = {f[:-6] for f in names if f.endswith(".quick")}
    ready = sorted((int(m[1]), int(m[2])) for f in names
                   if (m := re.fullmatch(r"(\d+)-(\d+)\.ready", f))) if hints else []
    candidates = [k for k in ready if f"{k[0]}-{k[1]}" in hints and k != key]
    event = {"waiting": len(candidates), "decision": "base"}
    if row["extra"]:
        if row["quick"]:
            event["decision"] = "already_quick"
        elif not candidates:
            event["decision"] = "no_candidate"
        elif row["advanced"]:
            event["decision"] = "protected"
        else:
            try:
                protected = (folder / "next.lock").read_text(encoding="ascii")
            except FileNotFoundError:
                protected = ""
            except (OSError, UnicodeError):
                event["decision"] = "unknown"
                row["quick_shadow"] = event
                return
            if protected == str(key[1]):
                event["decision"] = "protected"
            else:
                # The extra slot already has a winner. Moving a short job here costs it a turn.
                event.update(decision="tradeoff", positions=ready.index(candidates[0]),
                             ready_ms=max(0, (time.perf_counter_ns() - candidates[0][0]) // 1_000_000))
    row["quick_shadow"] = event


def external_lock(policy):
    resource = user_settings()[1].get("external_resource")
    if not resource:
        return None
    root = policy.get(resource["root_key"])
    bench = os.environ.get(resource["env"])
    if not root or not bench or not Path(root).is_absolute():
        return None
    if os.path.normcase(os.path.normpath(bench)) == os.path.normcase(os.path.normpath(root)):
        return Path(root) / resource["lock"]


def gpu_busy(lock):
    # Only the owner can reclaim stale files.
    resource = user_settings()[1]["external_resource"]
    def fresh(path, seconds):
        try:
            return time.time() - path.stat().st_mtime < seconds
        except FileNotFoundError:
            return False

    # A native waiter creates the lock before dropping its ticket.
    try:
        with os.scandir(lock.parent / resource["queue"]) as tickets:
            for entry in tickets:
                if re.fullmatch(r"[0-9]+-[0-9]+-[0-9]*", entry.name) and fresh(entry, resource["ticket_seconds"]):
                    return True
    except FileNotFoundError:
        pass
    return fresh(lock, resource["lock_seconds"])


def admit(stack, folder, key, slots, maximum, margin, reserve, blocked, row, deadline):
    # Only the first two ready requests compete for the allocator. Recheck under the
    # same lock as older launchers before allocating a physical turn.
    names = os.listdir(folder)
    earlier = sum(int(m[1]) < key[0] for f in names if (m := re.fullmatch(r"(\d+)-\d+\.ready", f)))
    if earlier >= 2 or sum(f.endswith(".turn") and f[:-5].isdigit() for f in names) >= maximum:
        margin.previous = None
        return False
    with allocator(folder):
        names = os.listdir(folder)
        winner, displaced = ready_order(names, folder, reserve)
        turns = [int(m[1]) for f in names if (m := re.fullmatch(r"(\d+)\.turn", f))]
        rank = len(turns) + 1
        if winner != key or rank > maximum or (rank > slots and
                not all(f"{n}.active" in names for n in turns)):
            margin.previous = None
            return False
        if rank > slots and not margin.ready(frozenset(turns)):
            return False
        if blocked() or time.monotonic() >= deadline:
            return False
        number = max(turns, default=0) + 1
        fd = temporary_ticket(stack, folder / f"{number}.turn")
        os.set_inheritable(fd, True)
        if maximum > slots:
            temporary_ticket(stack, folder / f"{number}.active")
        if displaced is not None:
            (folder / "next.lock").write_text(str(displaced), encoding="ascii")
        row.update(admitted=time.monotonic(), ticket=number, rank=rank,
                   extra=rank > slots, advanced=displaced is not None)
    if "adaptive_shadow" in row:
        try:
            observe_admission(stack, folder, names, key[1], row)
        except OSError:
            pass  # Optional telemetry cannot veto a granted turn.
    if "quick" in row:
        observe_quick(row, names, key, folder)
    return True


@contextmanager
def graphics_turn(resource=None, quick=False):
    """Wait for an exclusive resource before competing for a global turn."""
    policy = queue_settings()
    slots = policy["slots"]
    folder = Path(policy["directory"])
    maximum = policy.get("max_slots", slots)
    timings = policy.get("timings", False)
    reserve = policy.get("reserve_resources", False)
    shadow = timings and policy.get("quick_shadow") is True
    if (type(slots) is not int or slots < 1 or not folder.is_absolute()
            or type(maximum) is not int or maximum < slots or type(timings) is not bool or type(reserve) is not bool):
        raise SystemExit("Invalid browser queue settings. No test ran.")
    if os.environ.get("BROWSER_USE_IN_TURN"):
        raise SystemExit("Nested browser launcher. Run the whole test through one launcher.")

    deadline = time.monotonic() + user_settings()[1].get("timeout_seconds", 600)

    def wait():
        if time.monotonic() >= deadline:
            row["result"] = "timeout"
            print("Browser queue timed out before launch. No test ran.", file=sys.stderr)
            raise SystemExit(75)
        time.sleep(1)

    arrival = time.perf_counter_ns()
    with measure_turn(folder, timings) as row, ExitStack() as stack:
        if timings:
            row["stages"] = True
        if timings and policy.get("adaptive_shadow") is True:
            row["adaptive_shadow"] = {"decision": "unknown"}
        if shadow:
            row["quick"] = quick
        marker = None
        ahead = None
        if resource is not None:
            if Path(resource).is_absolute():
                marker = Path(resource)
                resource = os.path.normcase(os.path.normpath(resource))
            elif not re.fullmatch(r"[A-Za-z0-9_.-]+", resource):
                raise SystemExit("Use a shared resource name or an absolute project lock path.")
            ahead = resource_ticket(stack, folder, resource)
        gpu = external_lock(policy)
        common = None
        if gpu:
            row["gpu_guard"] = True
            common = os.path.normcase(os.path.normpath(gpu))
            if resource == common:
                marker = common = None  # Already reserved. Check its heartbeat below.

        def blocked():
            return (marker and marker.exists()) or (gpu and gpu_busy(gpu))

        gpu_ticket = stack.enter_context(ExitStack())
        gpu_ahead = None

        def resource_busy():
            nonlocal gpu_ahead
            # Acquire any extra key first. If it becomes unavailable, let others use the GPU.
            if (ahead and ahead()) or (marker and marker.exists()):
                if gpu_ahead:
                    gpu_ticket.close()
                    gpu_ahead = None
                return True
            if common and not gpu_ahead:
                gpu_ahead = resource_ticket(gpu_ticket, folder, common)
            return (gpu_ahead and gpu_ahead()) or (gpu and gpu_busy(gpu))

        if resource_busy():
            print("Browser queue: waiting for resource outside the graphics queue", file=sys.stderr)
        waiting = False
        while "admitted" not in row:
            while resource_busy():
                wait()
            margin = Headroom()
            queued = time.monotonic()
            try:
                with ExitStack() as eligible:
                    with allocator(folder):
                        key = (time.perf_counter_ns(), arrival)
                        temporary_ticket(eligible, folder / f"{key[0]}-{arrival}.ready")
                        if shadow and quick:
                            try:
                                temporary_ticket(eligible, folder / f"{key[0]}-{arrival}.quick")
                            except OSError:
                                row["quick_marker_failed"] = True
                    while True:
                        if blocked():
                            row["collisions"] += 1
                            if not reserve:
                                row["result"] = "lock_busy"
                                print("Project lock became busy. No test ran.", file=sys.stderr)
                                raise SystemExit(75)
                            print("Browser queue: lock busy, retaining resource order outside slots",
                                  file=sys.stderr)
                            break
                        if admit(stack, folder, key, slots, maximum, margin, reserve, blocked, row, deadline):
                            break
                        if not waiting:
                            print(f"Browser queue: waiting, slots {slots}-{maximum}", file=sys.stderr)
                            waiting = True
                        wait()
            finally:
                row["ready_seconds"] += row.get("admitted", time.monotonic()) - queued
        os.environ["BROWSER_USE_IN_TURN"] = "1"
        print(f"Browser queue: admitted ticket {row['ticket']}, rank {row['rank']}, "
              f"slots {slots}-{maximum}", file=sys.stderr, flush=True)
        yield row


def primary_screen():
    """Read physical primary monitor pixels without changing the user's display."""
    user = ct.WinDLL("user32", use_last_error=True)
    dpi = user.SetThreadDpiAwarenessContext
    dpi.restype = win.HANDLE
    dpi.argtypes = [win.HANDLE]
    previous = dpi(-4)  # PER_MONITOR_AWARE_V2
    if not previous:
        raise ct.WinError(ct.get_last_error())
    try:
        return user.GetSystemMetrics(0), user.GetSystemMetrics(1)
    finally:
        dpi(previous)


def read_stages(path, row):
    """Accept only bounded, non-overlapping runner durations, never arbitrary runner data."""
    fields = {"before_browser_ms", "browser_ms", "after_browser_ms"}
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 512:
            return
        with path.open("rb") as stream:
            data = json.loads(stream.read(513))
        if (type(data) is dict and data and data.keys() <= fields
                and all(type(v) is int and v >= 0 for v in data.values())
                and sum(data.values()) <= row["runner_ms"] + 2):
            row.update(data)
            path.unlink()
    except (OSError, ValueError, RecursionError):
        pass


def verify_desktop(browser_pid=None):
    """Check the calling desktop and, when supplied, a window owned by this exact browser."""
    user = ct.WinDLL("user32", use_last_error=True)
    user.GetThreadDesktop.restype = win.HANDLE
    desktop = user.GetThreadDesktop(ct.windll.kernel32.GetCurrentThreadId())
    name = ct.create_unicode_buffer(260)
    expected = os.environ.get("BROWSER_USE_DESKTOP", "")
    if (not desktop or not user.GetUserObjectInformationW(win.HANDLE(desktop), 2, name, ct.sizeof(name), None)
            or not re.fullmatch(r"browser-test-[a-f0-9]{32}", expected) or name.value != expected
            or os.environ.get("BROWSER_USE_IN_TURN") != "1"):
        raise SystemExit(f'No private desktop. Run: python -I -B "{Path(__file__).absolute()}" node.exe test.mjs')
    if browser_pid is None:
        return
    if not 0 < browser_pid < 2**32:
        raise SystemExit("Invalid browser PID.")
    found = False

    @ct.WINFUNCTYPE(win.BOOL, win.HWND, win.LPARAM)
    def visit(hwnd, unused):
        nonlocal found
        owner = win.DWORD()
        user.GetWindowThreadProcessId(win.HWND(hwnd), ct.byref(owner))
        if owner.value == browser_pid:
            found = True
            return False
        return True

    user.EnumDesktopWindows(win.HANDLE(desktop), visit, 0)
    if not found:
        raise SystemExit("Browser window missing from this private desktop. Stop before input.")
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = win.HANDLE
    proc = kernel.OpenProcess(0x1000, False, browser_pid)
    if not proc:
        raise ct.WinError(ct.get_last_error())
    try:
        path = ct.create_unicode_buffer(32768)
        length = win.DWORD(len(path))
        if not kernel.QueryFullProcessImageNameW(win.HANDLE(proc), 0, path, ct.byref(length)):
            raise ct.WinError(ct.get_last_error())
        if Path(path.value).name.lower() != "chrome-headless-shell.exe":
            raise SystemExit("Expected Playwright Headless Shell. Stop before input.")
        print(json.dumps(path.value))
    finally:
        kernel.CloseHandle(win.HANDLE(proc))


def main(args):
    if args[:1] == ["--verify-desktop"] and len(args) <= 2:
        verify_desktop(int(args[1]) if len(args) == 2 else None)
        return 0
    if args == ["--screen-size"]:
        print(*primary_screen(), sep=",")
        return 0
    resource = None
    quick = False
    while args:
        if args[0] == "--quick" and not quick:
            quick, args = True, args[1:]
        elif args[0] == "--resource" and resource is None and len(args) >= 3:
            resource, args = args[1], args[2:]
        else:
            break
    exe = shutil.which(args[0]) if args else None
    if not exe or not exe.lower().endswith(".exe"):
        raise SystemExit("Usage: python private-desktop.py [--quick] [--resource KEY] <executable.exe> [args ...]")
    check_browser(exe, args[1:])  # Fail before waiting, then recheck files after admission.
    with graphics_turn(resource, quick) as row:
        row["result"] = "preflight"
        check_browser(exe, args[1:])
        # Allocate a temporary profile root only after admission.
        scratch = os.path.abspath(tempfile.mkdtemp(prefix="browser-test-"))
        try:
            os.environ.update(TEMP=scratch, TMP=scratch, TMPDIR=scratch)
            row["result"] = "interrupted"
            stages = Path(scratch) / f"browser-stages-{uuid.uuid4().hex}.json"
            if row.get("stages"):
                os.environ["BROWSER_USE_STAGE_FILE"] = str(stages)
            else:
                os.environ.pop("BROWSER_USE_STAGE_FILE", None)
            code = run_private(exe, args, row)
            if row.get("stages"):
                read_stages(stages, row)
            row.update(result="finished", exit_code=code)
            return code
        finally:
            try:
                os.rmdir(scratch)  # Empty directories only. Preserve evidence on failure.
            except FileNotFoundError:
                pass
            except OSError:
                print(f"Review temporary files from this run: {scratch}", file=sys.stderr)


def run_private(exe, args, row):
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    user = ct.WinDLL("user32", use_last_error=True)
    user.CreateDesktopW.restype = win.HANDLE
    user.CreateDesktopW.argtypes = [win.LPCWSTR, win.LPCWSTR, win.LPVOID,
                                    win.DWORD, win.DWORD, win.LPVOID]
    name = "browser-test-" + uuid.uuid4().hex
    desktop = user.CreateDesktopW(name, None, None, 0, 0x10000000, None)
    if not desktop:
        raise ct.WinError(ct.get_last_error())
    proc = ProcessInfo()
    with ExitStack() as owned:
        owned.callback(user.CloseDesktop, win.HANDLE(desktop))
        startup = runner_startup(kernel, owned)
        info = startup.info
        info.desktop = name
        os.environ["BROWSER_USE_DESKTOP"] = name
        # Only the child on the new desktop should resolve the usual bundled browsers.
        if queue_only():
            del os.environ["PLAYWRIGHT_BROWSERS_PATH"]
        width, height = primary_screen()
        os.environ.update(BROWSER_USE_SCREEN_WIDTH=str(width), BROWSER_USE_SCREEN_HEIGHT=str(height))
        # Initial window hint only. Playwright controls each page's CSS viewport.
        info.position_size_and_counts[2:4] = width, height
        info.flags = 0x103  # STARTF_USESTDHANDLES | STARTF_USESIZE | STARTF_USESHOWWINDOW (hidden)
        command = ct.create_unicode_buffer(subprocess.list2cmdline([exe, *args[1:]]))
        with open(os.devnull, "rb") as null:
            info.stdin, info.stdout, info.stderr = [
                msvcrt.get_osfhandle(f.fileno()) for f in (null, sys.stdout, sys.stderr)
            ]
            for handle in (info.stdin, info.stdout, info.stderr):
                os.set_handle_inheritable(handle, True)
            started = time.monotonic()
            flags = 0x08000000 | 0x00080000  # CREATE_NO_WINDOW | EXTENDED_STARTUPINFO_PRESENT
            if not kernel.CreateProcessW(exe, command, None, None, True,
                                         flags, None, None, ct.byref(startup), ct.byref(proc)):
                raise ct.WinError(ct.get_last_error())
            owned.callback(kernel.CloseHandle, win.HANDLE(proc.process))
            owned.callback(kernel.CloseHandle, win.HANDLE(proc.thread))
        print(f"Private desktop {name}, runner PID {proc.pid}", file=sys.stderr, flush=True)
        process = win.HANDLE(proc.process)
        if wait_for_runner(kernel, process, row) != 0:
            raise ct.WinError(ct.get_last_error())
        if row.get("stages"):
            row["setup_ms"] = round((started - row["admitted"]) * 1000)
            row["runner_ms"] = round((time.monotonic() - started) * 1000)
        code = win.DWORD()
        if not kernel.GetExitCodeProcess(process, ct.byref(code)):
            raise ct.WinError(ct.get_last_error())
        return code.value


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
