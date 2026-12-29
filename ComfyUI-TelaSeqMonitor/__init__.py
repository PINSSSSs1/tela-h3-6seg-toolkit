# -*- coding: utf-8 -*-
"""续接步骤监视器（独立新节点，与 bz-step-monitor 并存，不动原插件）

- 前端 JS(momitor_seq_v1.js) 监听 ComfyUI 的 progress_state / executed 事件，
  显示每个续接段 (MieTelaSegmentSamplerV1) 的每步耗时、本段总计、全程总计。
- 后台补丁：Tela 的续接回放（input latent -> refine 路径）原本不往 ComfyUI 报进度；
  这里只在运行时给它的 config JSON 补上 progress_file、并把进度回调接回 ComfyUI。
  不改原插件任何文件。
"""

from .progress_patch import install_async
from .precond_cache import install_async as _install_precond_async

# 插件一加载就尝试打补丁；如果这时 Tela 插件还没加载完，后台线程会等它
install_async()
# 方案一：续接段（B–F）文本条件缓存查询（先查预编码缓存，命中就不加载编码器）
_install_precond_async()


class TelaSeqStepMonitor:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {}}

    RETURN_TYPES = ()
    RETURN_NAMES = ()
    FUNCTION = "run"
    CATEGORY = "Mie/Tela"
    OUTPUT_NODE = True

    def run(self):
        install_async()
        return {"ui": {"text": ["续接步骤监视器（运行时会实时刷新）"]}}


class TelaReleaseWorkerBeforeDecode:
    """解码前把 tela 渲染 worker 停掉，把那 20 GB 内存还回来。

    Mie-Tela 的停 worker 钩子挂在 comfy.model_management.free_memory 上：
    调 free_memory(1e30, 显卡) 时它走 release_for_pressure(..., close=True) 直接关 worker，
    等于把 12-27 那次“显存不够→顺手停 worker”的巧合变成到点必做。
    这个节点只是把 latent 原样透传，不碰预编码缓存。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"latent": ("LATENT",)}}

    RETURN_TYPES = ("LATENT",)
    RETURN_NAMES = ("latent",)
    FUNCTION = "run"
    CATEGORY = "Mie/Tela"
    OUTPUT_NODE = False

    def run(self, latent):
        try:
            import gc
            import torch
            import comfy.model_management as mm
            mm.free_memory(1e30, mm.get_torch_device())
            gc.collect()
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            print("[Tela预解码] 已请求停掉 tela worker / 释放内存，继续解码")
        except Exception as error:
            print("[Tela预解码] 停 worker 时出问题（照常继续解码）: %s" % error)
        return (latent,)


NODE_CLASS_MAPPINGS = {"TelaSeqStepMonitor": TelaSeqStepMonitor,
                       "TelaReleaseWorkerBeforeDecode": TelaReleaseWorkerBeforeDecode}
NODE_DISPLAY_NAME_MAPPINGS = {"TelaSeqStepMonitor": "⏱️ 续接步骤监视",
                              "TelaReleaseWorkerBeforeDecode": "🧹 解码前停 tela worker"}

WEB_DIRECTORY = "./web"
