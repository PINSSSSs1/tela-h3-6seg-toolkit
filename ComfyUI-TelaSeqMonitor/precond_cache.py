# -*- coding: utf-8 -*-
r"""续接段（B–F）文本条件的预编码缓存 —— 方案一。

背景：B–F 段走 input latent 回放时，Mie-Tela 的 encode_conditions 会临时加载
15.7 GB 的 ConvRot 文本编码器；ComfyUI 一申请显存就会把驻留的 Tela worker 赶走，
每段重启 worker 白花约 9 分钟。

做法：用 tela_seq_preencode.py 把 B–F 五段的 conditioning 一次编好存盘
（J:\tela sm75\precond\<指纹>.pt）。运行时给 sampler_node.encode_conditions 包一层：
指纹对得上就直接读缓存并返回 (positive, None)，不加载编码器、不碰显存，
worker 就能从 A 段一直活到 F 段。指纹对不上（改了提示词/参考图/尺寸）就
老实走原路径——只是慢，不会出错。

指纹 = 模式 + 画布宽高帧数 + 提示词 + 每张参考图的像素哈希 + 三个模型文件名。
脚本和运行时都用这里的 cache_key()，保证算出来是同一个值。
"""

import hashlib
import logging
import os
import sys
import threading
import time
from pathlib import Path

import torch

CACHE_DIR = Path(os.environ.get("TELA_PRECOND_DIR") or r"J:\tela sm75\precond")
_log = logging.getLogger("TelaSeqPrecond")


def picture_digest(picture):
    """先归一成 float32 连续 CPU 内存再算哈希，脚本/运行时得到的必须是同一个值。"""
    t = picture.detach().to(device="cpu", dtype=torch.float32).contiguous()
    return hashlib.sha1(t.numpy().tobytes()).hexdigest()


def cache_key(mode, geometry, prompt, pictures, text_encoder, video_vae, audio_vae):
    h = hashlib.sha1()
    h.update(b"tela-seq-precond-v1\n")
    w, hgt, frames = geometry
    h.update(f"{mode}|{int(w)}x{int(hgt)}x{int(frames)}\n".encode("utf-8"))
    h.update(str(prompt).encode("utf-8"))
    h.update(b"\n")
    h.update(f"te={text_encoder}|vv={video_vae}|av={audio_vae}|pics={len(pictures)}\n".encode("utf-8"))
    for pic in pictures:
        h.update(picture_digest(pic).encode("ascii") + b"\n")
    return h.hexdigest()


def cache_path(key):
    return CACHE_DIR / f"{key}.pt"


def _patch_sampler(mod):
    if getattr(mod, "_tela_seq_precond_patched", False):
        return True
    original = getattr(mod, "encode_conditions", None)
    if original is None:
        return False
    logger = getattr(mod, "logger", _log)

    def cached_encode_conditions(mode, geometry, prompt, first, last, pictures, guide, sound, *,
                                 text_encoder, video_vae, audio_vae, vae_cache=None,
                                 audio_references=(), include_guide_audio=None):
        usable = (mode == "Ref2VA" and first is None and last is None and guide is None
                  and sound is None and not audio_references)
        if usable:
            try:
                key = cache_key(mode, geometry, prompt, pictures, text_encoder, video_vae, audio_vae)
                path = cache_path(key)
                if path.is_file():
                    positive = torch.load(path, map_location="cpu", weights_only=False)
                    logger.info("[Tela预编码] 命中缓存 %s（%s），不加载文本编码器", key[:12], path.name)
                    return positive, None
                logger.info("[Tela预编码] 未命中 %s（要 %s），走原来的编码路径",
                            key[:12], path.name)
            except Exception as error:  # 缓存只是加速，坏了也必须回退原路径
                logger.warning("[Tela预编码] 查缓存出错，回退原路径：%s", error)
        return original(mode, geometry, prompt, first, last, pictures, guide, sound,
                        text_encoder=text_encoder, video_vae=video_vae, audio_vae=audio_vae,
                        vae_cache=vae_cache, audio_references=audio_references,
                        include_guide_audio=include_guide_audio)

    mod.encode_conditions = cached_encode_conditions
    mod._tela_seq_precond_patched = True
    try:
        _log.info("[Tela预编码] 缓存补丁已生效：encode_conditions 已包好，命中缓存就不加载编码器")
    except Exception:
        pass
    return True


_started = False


def _find_sampler():
    for m in list(sys.modules.values()):
        try:
            f = (getattr(m, "__file__", "") or "").replace("\\", "/")
        except Exception:
            continue
        if "/ComfyUI-Mie-Tela/" in f and f.endswith("/sampler_node.py"):
            return m
    return None


def install():
    mod = _find_sampler()
    if mod is None:
        return False
    try:
        return _patch_sampler(mod)
    except Exception:
        return False


def install_async():
    global _started
    if install():
        return
    if _started:
        return
    _started = True

    def loop():
        for _ in range(600):  # 最多等 5 分钟
            time.sleep(0.5)
            try:
                if install():
                    return
            except Exception:
                pass

    threading.Thread(target=loop, daemon=True, name="tela-seq-precond-patch").start()
