"""Sample Colab workload proving execution on Colab + checkpoint save/resume."""
import os
import platform
import socket
import sys
import time

try:
    import psutil
    mem_gb = round(psutil.virtual_memory().total / 1e9, 2)
    mem_avail_gb = round(psutil.virtual_memory().available / 1e9, 2)
except Exception:
    mem_gb = None
    mem_avail_gb = None

ckpt = jarvis_load_checkpoint({"completed_steps": [], "partial_sum": 0})
print(f"RESUMING_FROM_CKPT: {ckpt}", flush=True)

steps = [
    ("step1_env_probe", 10),
    ("step2_compute_chunk", 20),
    ("step3_finalize", 30),
]

for name, val in steps:
    if name in ckpt["completed_steps"]:
        print(f"SKIP_ALREADY_DONE: {name}", flush=True)
        continue
    time.sleep(0.5)
    ckpt["completed_steps"].append(name)
    ckpt["partial_sum"] += val
    ckpt["last_host"] = platform.node()
    jarvis_save_checkpoint(ckpt)
    print(f"COMPLETED_STEP: {name} partial_sum={ckpt['partial_sum']}", flush=True)

report = {
    "ok": True,
    "host": platform.node(),
    "fqdn": socket.getfqdn(),
    "platform": platform.platform(),
    "cpu_cores": os.cpu_count(),
    "mem_total_gb": mem_gb,
    "mem_avail_gb": mem_avail_gb,
    "python": sys.version.split()[0],
    "final_checkpoint": ckpt,
}
print("COLAB_REPORT_JSON:", report, flush=True)
