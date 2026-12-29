# -*- coding: utf-8 -*-
"""给 Tela 续接回放（refine / input latent 路径）补上 ComfyUI 进度上报。

Tela 插件只在 empty-latent 的 generate_latent 路径里传了 progress_file / on_progress；
续接回放走的是 refine_node._replay_request -> try_resident_task / run_output_process，
那里没有传进度参数，所以 ComfyUI 收不到 B 段之后的 progress_state。

做法（不修改原插件文件）：运行时把 refine_node 模块里的 try_resident_task 和
run_output_process 包一层 —— 往它写好的 config JSON 里补 "progress_file"，
并把 on_progress=backend.make_comfy_progress_callback() 塞进去。
"""

import json
import sys
import threading
import time
from pathlib import Path

_lock = threading.Lock()
_done = False
_started = False


def _find_modules():
    refine = backend = None
    for m in list(sys.modules.values()):
        try:
            f = (getattr(m, "__file__", "") or "").replace("\\", "/")
        except Exception:
            continue
        if "/ComfyUI-Mie-Tela/" not in f:
            continue
        if f.endswith("/refine_node.py"):
            refine = m
        elif f.endswith("/backend.py"):
            backend = m
    return refine, backend


def _add_progress_to_config(config_path):
    p = Path(str(config_path))
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    pf = cfg.get("progress_file")
    if pf:
        return Path(pf)
    pf = p.with_suffix(".progress.json")
    cfg["progress_file"] = str(pf)
    try:
        p.write_text(json.dumps(cfg), encoding="utf-8")
    except Exception:
        return None
    return pf


def _patch(refine, backend):
    global _done
    if getattr(refine, "_tela_seq_progress_patched", False):
        _done = True
        return True
    orig_rot = getattr(refine, "run_output_process", None)
    orig_trt = getattr(refine, "try_resident_task", None)
    if orig_rot is None or orig_trt is None:
        return False

    def make_cb():
        try:
            return backend.make_comfy_progress_callback()
        except Exception:
            return None

    def patched_try_resident_task(*args, **kwargs):
        try:
            if kwargs.get("progress_file") is None and len(args) >= 3:
                cfgp = args[2]
                if str(cfgp).lower().endswith(".json"):
                    pf = _add_progress_to_config(cfgp)
                    if pf is not None:
                        kwargs["progress_file"] = pf
                        if kwargs.get("on_progress") is None:
                            kwargs["on_progress"] = make_cb()
        except Exception:
            pass
        return orig_trt(*args, **kwargs)

    def patched_run_output_process(*args, **kwargs):
        try:
            command = args[0] if args else kwargs.get("command")
            if (kwargs.get("progress_file") is None and command and len(command) >= 3
                    and str(command[1]).endswith("latent_worker.py")):
                pf = _add_progress_to_config(command[2])
                if pf is not None:
                    kwargs["progress_file"] = pf
                    if kwargs.get("on_progress") is None:
                        kwargs["on_progress"] = make_cb()
        except Exception:
            pass
        return orig_rot(*args, **kwargs)

    refine.run_output_process = patched_run_output_process
    refine.try_resident_task = patched_try_resident_task
    refine._tela_seq_progress_patched = True
    _done = True
    return True


def install():
    global _done
    with _lock:
        if _done:
            return True
        refine, backend = _find_modules()
        if refine is None or backend is None:
            return False
        try:
            return _patch(refine, backend)
        except Exception:
            return False


def install_async():
    global _started
    if _done:
        return
    with _lock:
        if _started:
            return
        _started = True
    if install():
        return

    def loop():
        for _ in range(600):  # 最多等 5 分钟
            time.sleep(0.5)
            try:
                if install():
                    return
            except Exception:
                pass

    threading.Thread(target=loop, daemon=True, name="tela-seq-progress-patch").start()
