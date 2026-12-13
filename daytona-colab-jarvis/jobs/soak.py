"""Hourly synthetic soak job — exercises the full unattended path end to end.

Run ONLY via `jarvis-cloud dispatch` (the wrapped path provides
jarvis_load_checkpoint / jarvis_save_checkpoint / jarvis_artifact):
direct tunnel -> Colab exec -> checkpoint round-trip -> artifact harvest.
Invoked hourly by phone/jarvis-soak.sh; a failure here means the
unattended path (tunnel, relay, or Colab) is broken even if interactive
commands look fine. Keep it tiny and CPU-only by design.
"""
import time

_ckpt = jarvis_load_checkpoint({})
_count = int(_ckpt.get("count", 0)) + 1
jarvis_save_checkpoint({"count": _count, "last_epoch": int(time.time())})

_path = "/content/jarvis-soak.txt"
with open(_path, "w", encoding="utf-8") as fh:
    fh.write("jarvis-soak count=%d\n" % _count)
jarvis_artifact(_path, label="soak-marker")
print("SOAK_OK count=%d" % _count, flush=True)
