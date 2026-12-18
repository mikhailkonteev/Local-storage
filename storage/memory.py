"""Ограничение памяти текущего процесса средствами ОС."""

import sys


def limit_memory(mib):
    if not 1 <= mib <= 1048576:
        raise ValueError("Лимит памяти задаётся в МиБ от 1 до 1048576")
    size = mib * 1024 * 1024
    if sys.platform == "win32":
        _windows_limit(size)
    else:
        import resource
        _, hard = resource.getrlimit(resource.RLIMIT_AS)
        resource.setrlimit(resource.RLIMIT_AS, (size, hard))


def _windows_limit(size):
    """Windows ограничивает память через объект Job."""
    import ctypes as ct
    from ctypes.wintypes import DWORD, HANDLE

    class Limits(ct.Structure):
        _fields_ = [
            ("time", ct.c_longlong * 2),
            ("flags", DWORD),
            ("min_working_set", ct.c_size_t),
            ("max_working_set", ct.c_size_t),
            ("processes", DWORD),
            ("affinity", ct.c_size_t),
            ("priority", DWORD),
            ("scheduling", DWORD),
            ("io_counters", ct.c_ulonglong * 6),
            ("process_memory", ct.c_size_t),
            ("job_memory", ct.c_size_t),
            ("peak_process", ct.c_size_t),
            ("peak_job", ct.c_size_t),
        ]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = HANDLE
    job = HANDLE(kernel.CreateJobObjectW(None, None))
    if not job:
        raise ct.WinError(ct.get_last_error())
    limits = Limits()
    limits.flags = 0x100  # JOB_OBJECT_LIMIT_PROCESS_MEMORY
    limits.process_memory = size
    try:
        # 9 — JobObjectExtendedLimitInformation.
        if not kernel.SetInformationJobObject(
            job, 9, ct.byref(limits), ct.sizeof(limits)
        ):
            raise ct.WinError(ct.get_last_error())
        if not kernel.AssignProcessToJobObject(job, HANDLE(-1)):
            raise ct.WinError(ct.get_last_error())
    finally:
        kernel.CloseHandle(job)
