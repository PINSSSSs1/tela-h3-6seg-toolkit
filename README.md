# tela-h3-6seg-toolkit

**Tela 6 段续接 · 超低配工具箱（6G 显存 / 32G 内存）**

ComfyUI + Mie-Tela（MiniMax H3）**6 段续接**工作流的小工具集。

**定位：超低配机器的跑通思路（6 GB 显存 + 32 GB 内存，RTX 2060 6G 实测），不是通用性能方案**——不换卡、不加显存，全是省内存、省重启、绕过慢路的土办法。
针对这种配置调过，解决两个坑：

1. 续接段（B–F）每段都要在 ComfyUI 里加载 15.7 GB 文本编码器 → 把驻留的 Tela worker 挤掉 → 每段白等约 9 分钟。
2. 整条 6 段（1178 帧）统一解码要一次申请 14.6 GB 内存，而这时 worker 还占着 20 GB → 解码 OOM。

## 包含

```
preencode/
  tela_seq_preencode.py      # B–F 段文本条件预编码（生成缓存 .pt）
  预编码5段缓存.bat           # 双击运行；每段单独一个进程（同一进程第二段起会掉进十几分钟的慢路）
ComfyUI-TelaSeqMonitor/      # ComfyUI 插件
  __init__.py                #   TelaSeqStepMonitor 续接步骤监视
                             #   TelaReleaseWorkerBeforeDecode 解码前停 tela worker 腾内存
  precond_cache.py           #   encode_conditions 预编码缓存查询补丁（命中就不加载编码器）
  progress_patch.py          #   续接回放路径的进度回调补丁
  web/monitor_seq_v1.js      #   监视节点前端
```

## 适用条件

- CPU 需要支持 **AVX（AVX1）**（实测机是 Xeon E5-2690 v2，只有 AVX1、无 AVX2）；AVX2 的 CPU 向下兼容 AVX，应该也能跑（未实测），更老的无 AVX 的 CPU 不行
- 显卡架构 **sm_75**（实测 RTX 2060 6G）；其它架构（sm_86、sm_89、sm_120 等）没验证过
- 6 GB 级显存 + 32 GB 内存，ComfyUI + Mie-Tela + Tela 0.5.25
- 6 段续接工作流：A 段生成 + B–F 段回放，最后 1178 帧统一解码

## 配套的 Tela sm_75 构建

对应的 Tela 可执行文件用 fork 里 Actions 编的 Windows sm_75 产物（artifact 名 `tela-windows-x86_64-cu134-sm75`，约 434 MB）：
https://github.com/PINSSSSs1/tela/actions/runs/50519832865/artifacts/17323330479
（下载需登录 GitHub 账号）

## 用法

1. `ComfyUI-TelaSeqMonitor/` 整个文件夹放进 `ComfyUI/custom_nodes/`，重启 ComfyUI。
2. 改路径：`preencode/tela_seq_preencode.py` 顶部的 `COMFY`、`PY_DIR`（以及 `TE_ROOTS` / `VAE_ROOTS`），
   `preencode/预编码5段缓存.bat` 里的 python 路径；缓存目录用环境变量 `TELA_PRECOND_DIR`（默认见 `precond_cache.py`）。
3. 改了 B–F 的提示词 / 参考图 / 尺寸后：**先停掉正在跑的 ComfyUI 任务**，双击 `预编码5段缓存.bat`（5 段约 10–13 分钟）。
4. 回 ComfyUI 跑 6段 工作流，B 段日志应出现 `[Tela预编码] 命中缓存`。
5. 工作流里在「LatentConcat(拼画面) → VAEDecode(统一解码)」之间插一个 `TelaReleaseWorkerBeforeDecode` 节点（latent 原样透传，解码前把 tela worker 停掉、把 20 GB 内存还回来）。

## 注意

- 预编码 bat 开头会 POST `/free`，会停掉正在干活的 Tela worker —— **任务跑着的时候不要按**。
- 缓存只是加速：提示词 / 参考图 / 尺寸变了指纹对不上，会自动回退原编码路径（慢一点，但不会出错）。
- 加了新节点后要重启一次 ComfyUI 才会加载。

## 来源与致谢

本仓库只是给别人的项目打补丁 / 加外挂的小工具，本体不是我们的：

- **Tela**（推理引擎，上游）：https://github.com/sfumato-ai/tela ——本仓库配套的 sm_75 构建见上方 artifact（0.5.25 自编译）
- **ComfyUI-Mie-Tela**（把 Tela 接进 ComfyUI 的节点插件，MIT）：https://github.com/MieMieeeee/ComfyUI-Mie-Tela
- **ComfyUI**：https://github.com/comfyanonymous/ComfyUI

`ComfyUI-TelaSeqMonitor` 是挂在 Mie-Tela 上的附加插件（不改原插件文件，只运行时打补丁）；`preencode` 脚本调用的是 ComfyUI 的文本编码器接口。