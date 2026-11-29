# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all, copy_metadata

# 本体 slim：不再随包携带角色素材（走按需下载 ~489MB）与语音运行时重依赖（torch/
# transformers/qwen_asr 等 ~700MB，走「首次用语音时点按钮下载运行时包」）。
# assets 里除 characters/ 外的内容（图标/表情包/聊天音效/字体等）仍随包。
_here = os.path.dirname(os.path.abspath(SPEC))
_datas = [
    ('pet/menu_templates', 'pet/menu_templates'),
    ('pet/persona_presets', 'pet/persona_presets'),
    ('pet/companion/prompts', 'pet/companion/prompts'),
    ('pet/companion/assets', 'pet/companion/assets'),
    ('LICENSE', '.'),
    ('THIRD_PARTY_NOTICES.md', '.'),
    # 角色包清单：内置一份，首次启动自举默认角色（下载角色素材）时无需先联网
    # 拿清单，国内镜像不稳定的机器也能拿到下载地址。放包根，character_bootstrap
    # 按 pet 包父目录 / _MEIPASS 查找。
    ('packs-index.json', '.'),
]
# assets 下除 characters 外的每个子目录/文件单独加，跳过 characters（按需下载）
_assets_dir = os.path.join(_here, 'assets')
if os.path.isdir(_assets_dir):
    for _name in os.listdir(_assets_dir):
        if _name == 'characters':
            continue
        _full = os.path.join(_assets_dir, _name)
        _datas.append((_full, os.path.join('assets', _name)))
datas = _datas
binaries = []
hiddenimports = []
# HDR 抓帧要 numpy（截图画质）；缺了会回落 GDI，但打包应带上
tmp_ret = collect_all('numpy')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('imageio_ffmpeg')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('certifi')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('tzdata')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('psutil')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('keyring')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('win32ctypes')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('PySide6.QtMultimedia')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('edge_tts')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('aiofiles')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('aiohttp')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('tabulate')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
# 语音助手：本地 Qwen3-ASR 听写（麦克风）。
# 【本体 slim】torch/transformers/qwen_asr/modelscope/accelerate/librosa/safetensors/
# tokenizers/huggingface_hub/regex 等重依赖**不再打包**（约 700MB），改为首次用语音时
# 从国内镜像下载「语音运行时包」（见 pet/companion/runtime_pack.py，
# scripts/build_runtime_pack.py）。运行时包解到数据目录后会被注入 sys.path。
# 仍随包保留的：soundfile/sounddevice（PortAudio/libsndfile 二进制，语音录音必需且体积小）、
# zhconv（纯 py 很小，voice_assistant 直接用）；numpy/onnxruntime/av（截屏 OCR 与 HDR 用）。
for _pkg in ('soundfile', 'sounddevice', 'zhconv', 'numpy', 'onnxruntime', 'av', 'jinja2', 'markupsafe'):
    tmp_ret = collect_all(_pkg)
    datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# 【语音识别子进程】qwen_asr/torch/transformers 是「按需下载运行时包」在运行时从外部
# site-packages 加载的，打包分析阶段看不到它们的依赖，导致这几条链用到的**标准库外围
# 模块**没被打进冻结包（实测 graphlib 缺失，子进程 import qwen_asr 直接崩：No module
# named 'graphlib'）。这里显式补上这些标准库模块，保证 --asr-worker 子进程也能 import。
hiddenimports += ['graphlib', 'pickletools', 'filecmp', 'cProfile', 'profile', 'pstats']

# 【语音识别子进程】transformers 运行时会 `importlib.metadata.version('packaging')`，
# 光能 import packaging 不够，还要它的 .dist-info 元数据；而 packaging 是随包(在 PYZ)
# 不在运行时包里，早先静态分析带不进 dist-info，导致子进程报
# `No package metadata was found for 'packaging'`。这里显式把几个关键包的元数据一起打包。
for _meta in ('packaging', 'numpy'):
    try:
        datas += copy_metadata(_meta)
    except Exception as _e:  # noqa: BLE001
        print('copy_metadata failed', _meta, _e)


a = Analysis(
    ['packaging/pet_entry.py'],
    pathex=['C:/Users/60965/WorkBuddy/2026-11-01-09-38-01/petd'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['gradio', 'gradio_client', 'flask', 'sox',
              # 本体 slim：语音运行时重依赖不打包（走按需下载）。
              # onnxruntime 的 pytorch 导出工具会 import torch 把整条 ASR 栈拖进来，
              # 这里用 excludes 强制剪除（即使被间接引用也不收集）。
              'torch', 'torchaudio', 'torchvision', 'torchgen',
              'transformers', 'qwen_asr', 'accelerate', 'modelscope',
              'librosa', 'safetensors', 'tokenizers', 'huggingface_hub',
              'scipy', 'sklearn', 'numba', 'llvmlite', 'nagisa',
              'onnxruntime.tools', 'onnxruntime.tools.pytorch_export_contrib_ops',
              'onnxruntime.transformers', 'onnxruntime.quantization',
              ],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='TeaEggPet',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon='assets/icon.ico',
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='TeaEggPet',
)
