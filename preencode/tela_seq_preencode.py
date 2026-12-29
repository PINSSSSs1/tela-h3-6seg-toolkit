# -*- coding: utf-8 -*-
"""Tela 续接（B–F 段）文本条件预编码 —— 方案一。

干嘛的：把 6 段续接工作流里 B–F 五段的「提示词 + 参考图」条件，用 ComfyUI 的
ConvRot 编码器一次编好，存到 J:\\tela sm75\\precond\\<指纹>.pt。
运行时 ComfyUI-TelaSeqMonitor 会给插件的 encode_conditions 加缓存查询：
指纹对得上就直接读缓存（不加载 15.7 GB 编码器），驻留的 Tela worker 不再被挤掉。

什么时候要重跑：
  - 改了 B–F 的提示词 / 参考图 / 宽高 / 时长 / 换了编码器文件 → 对应段指纹变了，重跑本脚本。
  - 跑之前最好把 ComfyUI 关掉（或者重启后还没跑过任务）—— 本脚本会先请 ComfyUI /free；
    真不够时会在 CUDA out of memory 报错处停下来给提示（不主动查显卡状态）。

用法：双击 预编码5段缓存.bat（等价于 "python_embeded\\python.exe" -u tela_seq_preencode.py）
  默认每个进程只编「下一段还没缓存的」，编完退出码 10 让 bat 再拉一个新进程接着来（每段都走快路）；
  可选参数：工作流 json 路径、--plan（只看计划）、--force（全在同一个进程里重编，会遇慢路，少用）。
"""

import gc
import importlib.util
import json
import os
import sys
import threading
import time

COMFY = r"J:\h3\ComfyUI-MINIMAX-20261019\ComfyUI"
PY_DIR = r"J:\h3\ComfyUI-MINIMAX-20261019\python_embeded"
DEFAULT_WORKFLOW = os.path.join(COMFY, r"user\default\workflows\tela一采工作流-排版-续接6段.json")
MONITOR_PY = os.path.join(COMFY, "custom_nodes", "ComfyUI-TelaSeqMonitor", "precond_cache.py")

HERE = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(HERE, "precond_run.log")
NEED_VRAM_MIB = 4000       # 开跑前显存至少要空这么多
DEFAULT_EST_SECONDS = 115  # 单段编码的预估耗时（之后用实测滚动平均）

TE_ROOTS = [r"C:\h3models\text_encoders", r"D:\h3models\text_encoders",
            os.path.join(COMFY, "models", "text_encoders"), r"J:\迅雷下载"]
VAE_ROOTS = [os.path.join(COMFY, "models", "vae"), r"C:\h3models\vae",
             r"D:\h3models\vae", r"J:\迅雷下载"]


class Reporter:
    """同时写屏幕和 precond_run.log。"""

    def __init__(self):
        self._fh = None
        try:
            self._fh = open(LOG_PATH, "a", encoding="utf-8")
            self._fh.write("\n" + "=" * 60 + "\n")
            self._fh.write("运行时间：%s\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
        except OSError:
            pass

    def say(self, text=""):
        print(text, flush=True)
        if self._fh:
            try:
                self._fh.write(text + "\n")
                self._fh.flush()
            except OSError:
                pass

    def close(self):
        try:
            if self._fh:
                self._fh.close()
        except OSError:
            pass


def _fmt(seconds):
    seconds = int(round(seconds))
    return "%d:%02d" % (seconds // 60, seconds % 60)


def _load_cache_module():
    spec = importlib.util.spec_from_file_location("tela_seq_precond_cache", MONITOR_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------- 读工作流 JSON 的小工具 ----------

def _link_table(wf):
    table = {}
    for item in wf.get("links", []):
        if isinstance(item, dict):
            table[item["id"]] = (item["origin_id"], item["origin_slot"],
                                 item["target_id"], item["target_slot"], item.get("type"))
        else:
            table[item[0]] = (item[1], item[2], item[3], item[4], item[5] if len(item) > 5 else None)
    return table


def _in_link(node, name):
    for item in node.get("inputs") or []:
        if item.get("name") == name:
            return item.get("link")
    return None


def _resolve(link_id, nodes, links, depth=0):
    """顺着连线找上游节点；旁路(mode=4)按同类型第一个输入穿透，静音(mode=2)返回 None。"""
    if link_id is None or depth > 40:
        return None
    item = links.get(link_id)
    if item is None:
        return None
    src, slot, _dst, _dslot, ltype = item
    node = nodes.get(src)
    if node is None:
        return None
    mode = node.get("mode", 0)
    if mode == 2:
        return None
    if mode == 4:
        out_type = ltype
        if out_type is None:
            outs = node.get("outputs") or []
            if slot < len(outs):
                out_type = outs[slot].get("type")
        for inp in node.get("inputs") or []:
            inner = inp.get("link")
            if inner is None:
                continue
            itype = str(inp.get("type") or "")
            if out_type and out_type in [part.strip() for part in itype.split(",")]:
                return _resolve(inner, nodes, links, depth + 1)
        return None
    return src, slot


def _scalar(nodes, links, link_id):
    """把数值链（PrimitiveInt/Float、ComfyMathExpression）算成一个数。"""
    got = _resolve(link_id, nodes, links)
    if got is None:
        return None
    node = nodes[got[0]]
    kind = node.get("type")
    wv = node.get("widgets_values") or []
    if kind in ("PrimitiveInt", "PrimitiveFloat", "INTConstant", "FloatConstant"):
        return wv[0]
    if kind == "ComfyMathExpression":
        env = {}
        for inp in node.get("inputs") or []:
            name = inp.get("name") or ""
            if name.startswith("values.") and inp.get("link") is not None:
                env[name.split(".", 1)[1]] = _scalar(nodes, links, inp.get("link"))
        expr = wv[0] if wv else None
        if not expr:
            return None
        return eval(expr, {"max": max, "min": min, "round": round, "abs": abs, "int": int,
                           "float": float, "pow": pow}, env)
    raise RuntimeError("不认识的数值节点 %s (#%s)" % (kind, got[0]))


def _segments_in_order(nodes, wf):
    """按 previous 连线把续接采样节点从 A 排到 F。"""
    links = _link_table(wf)
    samplers = [n for n in wf["nodes"] if n.get("type") == "MieTelaSegmentSamplerV1"]
    prev = {}
    for sampler in samplers:
        got = _resolve(_in_link(sampler, "previous"), nodes, links)
        prev[sampler["id"]] = got[0] if got else None
    heads = [s for s in samplers if prev[s["id"]] is None]
    if not heads:
        raise RuntimeError("找不到起手段（没有 previous 连线的采样节点）")
    order = [heads[0]]
    while True:
        nxt = [s for s in samplers if prev.get(s["id"]) == order[-1]["id"]]
        if not nxt:
            break
        order.append(nxt[0])
    return order


def _find_file(name, roots):
    name = str(name).replace("/", "\\")
    for root in roots:
        candidate = os.path.join(root, name)
        if os.path.isfile(candidate):
            return candidate
    raise FileNotFoundError("找不到模型文件 %s（找过：%s）" % (name, "；".join(roots)))


# ---------- 参考图：和运行时同一条路（LoadImage -> 1MP 缩放） ----------

def _materialize_image(node_id, nodes, links, comfy_modules, cache):
    node = nodes[node_id]
    kind = node.get("type")
    if kind == "LoadImage":
        name = node["widgets_values"][0]
        if name in cache:
            return cache[name]
        image, _mask = comfy_modules["nodes"].LoadImage().load_image(name)
        cache[name] = image
        return image
    if kind == "ResizeImageMaskNode":
        got = _resolve(_in_link(node, "input"), nodes, links)
        if got is None:
            raise RuntimeError("缩放节点 #%s 没有输入图" % node_id)
        image = _materialize_image(got[0], nodes, links, comfy_modules, cache)
        wv = node.get("widgets_values") or []
        how = wv[0] if wv else ""
        if how == "scale total pixels":
            return comfy_modules["post"].scale_total_pixels(image, float(wv[1]), wv[2])
        raise RuntimeError("缩放节点 #%s 的缩放方式 %r 没实现" % (node_id, how))
    raise RuntimeError("参考图链路里出现不认识的节点 %s (#%s)" % (kind, node_id))


def _spec_for(sampler, nodes, links, comfy_modules, image_cache):
    title = (sampler.get("title") or ("#%s" % sampler["id"])).strip()
    got = _resolve(_in_link(sampler, "prompt"), nodes, links)
    prompt = (nodes[got[0]].get("widgets_values") or [None])[0] if got else None
    if not isinstance(prompt, str) or not prompt.strip():
        raise RuntimeError("%s：没取到提示词" % title)

    got = _resolve(_in_link(sampler, "model"), nodes, links)
    if got is None:
        raise RuntimeError("%s：模型输入没接线" % title)
    wv = nodes[got[0]].get("widgets_values") or []
    if len(wv) < 4:
        raise RuntimeError("%s：模型节点 #%s 的取值不对：%r" % (title, got[0], wv))
    text_encoder, video_vae, audio_vae = wv[1], wv[2], wv[3]

    got = _resolve(_in_link(sampler, "samples"), nodes, links)
    if got is None:
        raise RuntimeError("%s：空 Latent 输入没接线" % title)
    latent_node = nodes[got[0]]
    width = _scalar(nodes, links, _in_link(latent_node, "width"))
    height = _scalar(nodes, links, _in_link(latent_node, "height"))
    frames = _scalar(nodes, links, _in_link(latent_node, "length"))
    geometry = (int(width), int(height), int(frames))

    got = _resolve(_in_link(sampler, "references"), nodes, links)
    pictures = []
    has_locks = False
    if got is not None:
        refs_node = nodes[got[0]]
        entries = []
        for inp in refs_node.get("inputs") or []:
            name = inp.get("name") or ""
            if name.startswith("reference_images.ref_image_"):
                try:
                    idx = int(name.rsplit("_", 1)[-1])
                except ValueError:
                    continue
                entries.append((idx, inp.get("link")))
        entries.sort()
        for _idx, link in entries:
            if link is None:
                continue
            res = _resolve(link, nodes, links)
            if res is None:
                continue
            pictures.append(_materialize_image(res[0], nodes, links, comfy_modules, image_cache))
        for lock_name in ("lock_first_frame", "lock_last_frame"):
            if _resolve(_in_link(refs_node, lock_name), nodes, links) is not None:
                has_locks = True

    return {
        "label": (title.split("·")[0].strip() or title),
        "title": title,
        "prompt": prompt,
        "geometry": geometry,
        "pictures": pictures,
        "text_encoder": text_encoder,
        "video_vae": video_vae,
        "audio_vae": audio_vae,
        "has_locks": has_locks,
    }


# ---------- 请 ComfyUI /free、OOM 提示 ----------

def _ask_comfy_free():
    import urllib.request
    req = urllib.request.Request(
        "http://127.0.0.1:8188/free",
        data=b'{"unload_models":true,"free_memory":true}',
        headers={"Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
        return True
    except Exception:
        return False


def _query_vram():
    """按用户许可，只用这一条 nvidia-smi 指令查显存；别的 GPU 查询一律不碰。"""
    import subprocess
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.free", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=20)
        line = (out.stdout or "").strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        used = float(parts[0].split()[0])
        free = float(parts[1].split()[0])
        return used, free
    except Exception:
        return None, None


def _oom_hint(rep):
    rep.say("")
    rep.say("  !! 显存不够（CUDA out of memory）。")
    rep.say("     多半是 ComfyUI 里还留着一个常驻的 tela worker（大约占 4 GB 显存）；")
    rep.say("     /free 只清得掉 ComfyUI 自己的模型缓存，清不掉它。")
    rep.say("     办 法：① 把 ComfyUI 关掉；② 或者重启 ComfyUI 后先别跑任务，马上回来跑这个 bat。")
    rep.say("")


# ---------- 带进度条的编码 ----------

SPIN = "|/-\\"


def _encode_with_progress(label, fn, estimate):
    """在后台线程跑编码，前台每秒刷新一行进度；返回 (结果, 耗时秒)。"""
    box = {}

    def runner():
        try:
            box["value"] = fn()
        except BaseException as error:  # 交回主线程抛
            box["error"] = error
        finally:
            box["done"] = True

    thread = threading.Thread(target=runner, daemon=True)
    t0 = time.time()
    thread.start()
    width = 26
    tick = 0
    while not box.get("done"):
        elapsed = time.time() - t0
        frac = min(0.96, elapsed / max(1.0, estimate))
        filled = int(width * frac)
        bar = "█" * filled + "░" * (width - filled)
        sys.stdout.write("\r  %s 编码中 [%s] %s / 预计约 %s  %s " % (
            label, bar, _fmt(elapsed), _fmt(estimate), SPIN[tick % 4]))
        sys.stdout.flush()
        tick += 1
        time.sleep(0.5)
    elapsed = time.time() - t0
    sys.stdout.write("\r" + " " * 96 + "\r")
    sys.stdout.flush()
    if "error" in box:
        raise box["error"]
    return box["value"], elapsed


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    force = "--force" in sys.argv
    plan_only = "--plan" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    workflow_path = args[0] if args else DEFAULT_WORKFLOW

    rep = Reporter()
    rep.say("=" * 60)
    rep.say(" Tela 续接段预编码（B–F）   %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    rep.say(" 工作流：%s" % workflow_path)
    rep.say("=" * 60)

    if COMFY not in sys.path:
        sys.path.insert(0, COMFY)
    if PY_DIR not in sys.path:
        sys.path.insert(0, PY_DIR)

    # 和 ComfyUI 主进程同样的运行参数（只影响加载策略，保证和运行时行为一致）
    try:
        import comfy.cli_args as _cli
        a = _cli.args
        a.lowvram = True
        a.force_fp16 = True
        a.disable_nvml_pressure = True
        a.disable_pinned_memory = True
        a.windows_standalone_build = True
    except Exception as error:
        rep.say("!! 没法设置 comfy 参数（继续跑）：%s" % error)

    # 动态显存（comfy_aimdo）要像 main.py 那样先初始化；不初始化的话 load_clip 会崩
    try:
        import comfy_aimdo.control as _aimdo_control
        _aimdo_control.init(simple_vram_headroom=None, nvml_pressure=False)
        import comfy.model_management as _mm
        import comfy.memory_management as _memm
        import comfy.model_patcher as _mp
        try:
            _aimdo_ok = _aimdo_control.init_devices((d.index, 0) for d in _mm.get_all_torch_devices())
        except TypeError:
            _aimdo_ok = _aimdo_control.init_devices(d.index for d in _mm.get_all_torch_devices())
        if _aimdo_ok:
            _mp.CoreModelPatcher = _mp.ModelPatcherDynamic
            _memm.aimdo_enabled = True
        if not _aimdo_ok:
            raise RuntimeError("comfy_aimdo init_devices 没成功")
    except Exception as error:
        rep.say("!! 动态显存初始化失败，没法继续：%s" % error)
        rep.close()
        raise

    cache_mod = _load_cache_module()
    cache_dir = cache_mod.CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)

    wf = json.load(open(workflow_path, encoding="utf-8"))
    nodes = {n["id"]: n for n in wf["nodes"]}
    links = _link_table(wf)
    order = _segments_in_order(nodes, wf)
    names = []
    for s in order:
        head = (s.get("title") or str(s["id"])).split("·")[0].strip()
        names.append(head or str(s["id"]))
    rep.say(" 段链：%s" % " → ".join(names))
    rep.say("")

    comfy_modules = {"nodes": __import__("nodes"),
                     "post": __import__("comfy_extras.nodes_post_processing", fromlist=["x"])}
    image_cache = {}
    specs = []
    for sampler in order[1:]:
        spec = _spec_for(sampler, nodes, links, comfy_modules, image_cache)
        if spec["has_locks"]:
            rep.say("  !! %s 带首/尾帧锁：这段不会走缓存（运行时照旧）" % spec["title"])
        key = cache_mod.cache_key("Ref2VA", spec["geometry"], spec["prompt"], spec["pictures"],
                                  spec["text_encoder"], spec["video_vae"], spec["audio_vae"])
        spec["key"] = key
        spec["path"] = cache_mod.cache_path(key)
        specs.append(spec)
        state = "✔ 已有缓存" if spec["path"].is_file() else "… 待编码"
        rep.say("  %s  %dx%dx%d  %d 张参考图  %d 字  →  %s" % (
            spec["label"], spec["geometry"][0], spec["geometry"][1], spec["geometry"][2],
            len(spec["pictures"]), len(spec["prompt"]), state))
    rep.say("")

    if plan_only:
        rep.say("--plan：只看计划，不加载模型。")
        rep.close()
        return

    todo = [s for s in specs if force or not s["path"].is_file()]
    if not todo:
        rep.say("五段缓存都齐了，不用编。")
        rep.close()
        return

    # 默认每个进程只编一段：新进程的第一段永远走快路（同一个进程里第 2 段起会掉进十几分钟的慢路）。
    # 后面还有没编的，就退出码 10 让 bat 再拉一个新进程接着来；--force 才在同一个进程里连着编。
    one_only = not force
    remaining = len(todo)
    if one_only:
        todo = todo[:1]

    rep.say("[1/4] 请 ComfyUI 放掉它缓存的模型（/free）")
    if _ask_comfy_free():
        rep.say("      已发出，等 5 秒……")
        time.sleep(5)
    else:
        rep.say("      ComfyUI 没开着或连不上 8188，跳过。")
    used_mb, free_mb = _query_vram()
    if used_mb is not None:
        rep.say("      显存：已用 %.2f GB，空闲 %.2f GB" % (used_mb / 1024.0, free_mb / 1024.0))
        if free_mb < NEED_VRAM_MIB:
            rep.say("  !! 显存不够（空闲不足 %.1f GB）：多半是 ComfyUI 里还留着常驻的 tela worker；" % (NEED_VRAM_MIB / 1024.0))
            rep.say("     把 ComfyUI 关掉（或重启后先别跑任务）再双击这个 bat。")
            rep.close()
            raise SystemExit(2)
    else:
        rep.say("      （查显存失败，跳过这一步）")
    rep.say("")

    te_path = _find_file(specs[0]["text_encoder"], TE_ROOTS)
    vae_path = _find_file(specs[0]["video_vae"], VAE_ROOTS)
    rep.say(" 文本编码器：%s" % te_path)
    rep.say(" 视频 VAE  ：%s" % vae_path)

    import comfy.sd
    import comfy.utils
    import torch
    from comfy_extras.nodes_minimax_h3 import MiniMaxH3ReferenceToVideo

    try:
        rep.say("")
        rep.say("[2/4] 加载文本编码器（约 1 分钟）……")
        t0 = time.time()
        clip = comfy.sd.load_clip(ckpt_paths=[te_path],
                                  embedding_directory=[os.path.join(COMFY, "models", "embeddings")],
                                  clip_type=comfy.sd.CLIPType.MINIMAX)
        rep.say("      完成 %s" % _fmt(time.time() - t0))

        rep.say("[3/4] 加载视频 VAE ……")
        t0 = time.time()
        weights, metadata = comfy.utils.load_torch_file(vae_path, return_metadata=True)
        vae = comfy.sd.VAE(sd=weights, metadata=metadata)
        vae.throw_exception_if_invalid()
        rep.say("      完成 %s" % _fmt(time.time() - t0))

        rep.say("")
        if one_only and remaining > 1:
            rep.say("[4/4] 编码：本进程只编 %s（一共 %d 段待编，剩下的下一段另起进程接着来）" % (todo[0]["label"], remaining))
        else:
            rep.say("[4/4] 编码（共 %d 段）" % len(todo))
        total_t0 = time.time()
        times = []
        estimate = DEFAULT_EST_SECONDS
        for index, spec in enumerate(todo, 1):
            width, height, frames = spec["geometry"]
            ref_images = {"ref_image_%d" % i: img for i, img in enumerate(spec["pictures"])}

            def job(spec=spec, width=width, height=height, frames=frames, ref_images=ref_images):
                return MiniMaxH3ReferenceToVideo.execute(
                    clip, spec["prompt"], width, height, frames,
                    vae=vae, audio_vae=None, ref_images=ref_images,
                    ref_videos=None, ref_video_audios=None, ref_audios=None).args[0]

            positive, elapsed = _encode_with_progress("%s (%d/%d)" % (spec["label"], remaining - len(todo) + index, remaining),
                                                      job, estimate)
            torch.save(positive, str(spec["path"]))
            del positive
            gc.collect()
            torch.cuda.empty_cache()
            times.append(elapsed)
            estimate = sum(times) / len(times)
            rep.say("  %s 编码完成 %s  →  %s" % (spec["label"], _fmt(elapsed), spec["path"].name))
    except Exception as error:
        if "out of memory" in str(error).lower():
            _oom_hint(rep)
            rep.close()
            raise SystemExit(2)
        raise

    total = time.time() - total_t0
    rep.say("")
    rep.say("=" * 60)
    if one_only and remaining > 1:
        rep.say(" 本进程编好了 %s（%s）；还剩 %d 段，马上另起进程接着来。" % (todo[0]["label"], _fmt(total), remaining - 1))
        rep.say("=" * 60)
        rep.close()
        raise SystemExit(10)
    rep.say(" 全部完成：%d 段，共 %s" % (len(todo), _fmt(total)))
    rep.say(" 各段用时：%s" % "、".join("%s %s" % (s["label"], _fmt(t)) for s, t in zip(todo, times)))
    rep.say(" 缓存目录：%s" % cache_dir)
    rep.say(" 现在可以回 ComfyUI 跑 6段 工作流了；B 段日志里应出现 [Tela预编码] 命中缓存。")
    rep.say("=" * 60)
    rep.close()


if __name__ == "__main__":
    main()
