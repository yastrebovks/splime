"""Return unused burst allocations when the existing request pool retires.

macOS's allocator can retain free pages after JSON/schema/catalog bursts. This
does not touch live objects, model holds, budgets, or runtime END accounting.
No timer or model monitor is added; the executor calls it only on retirement.
"""

import gc
import sys
import time

stats = {"passes": 0, "allocator_returned_bytes": 0, "gc_cpu_seconds": 0.0, "allocator_cpu_seconds": 0.0}


def reclaim():
    before = time.process_time()
    gc.collect(2)
    stats["gc_cpu_seconds"] += time.process_time() - before
    stats["passes"] += 1
    if sys.platform != "darwin":
        return 0
    before = time.process_time()
    import ctypes

    library = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    release = library.malloc_zone_pressure_relief
    release.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
    release.restype = ctypes.c_size_t
    returned = release(None, 0)
    stats["allocator_cpu_seconds"] += time.process_time() - before
    stats["allocator_returned_bytes"] += returned
    return returned
