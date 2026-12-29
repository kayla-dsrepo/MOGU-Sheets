# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, copy_metadata

datas = [("assets", "assets"), ("plugins", "plugins")]
binaries = []
hiddenimports = ["core.extractor", "core.cleaner", "core.settings", "pypdf"]

for cfg_name in ("routing_rules.json", "category_rules.json", "masking_config.json"):
    cfg_file = Path("config") / cfg_name
    if cfg_file.exists():
        datas.append((str(cfg_file), "config"))

for pkg in (
    "nicegui",
    "webview",
    "clr_loader",
    "pythonnet",
    "docling",
    "docling_core",
    "docling_parse",
    "docling_ibm_models",
    "pypdfium2",
    "rtree",
    "rapidocr_onnxruntime",
    "latex2mathml",
    "magika",
    "certifi",
    "pypdfium2_raw",
    "rapidocr",
    "onnxruntime",
    "transformers",
    "torchvision",
    "safetensors",
    "huggingface_hub",
    "kernels",
):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception:
        pass

for meta_pkg in (
    "torch",
    "torchvision",
    "transformers",
    "safetensors",
    "huggingface_hub",
    "kernels",
    "pillow",
    "docling",
    "docling-core",
    "docling-ibm-models",
    "docling-parse",
    "numpy",
    "pandas",
):
    try:
        datas += copy_metadata(meta_pkg)
    except Exception:
        pass

a = Analysis(
    ["app.py"],
    pathex=["."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "pytest",
        "_pytest",
        "IPython",
        "jupyter",
        "notebook",
        "matplotlib",
        "tkinter",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="MOGU Sheets",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon="assets/icon.ico",
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="MOGU Sheets",
)