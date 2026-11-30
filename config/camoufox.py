# -*- coding: utf-8 -*-
"""Camoufox + Playwright 自动化注册配置。"""
from config.env_loader import apply_env_overrides

# True=无头运行；False=显示浏览器窗口。默认显示窗口，便于观察注册流程。
CAMOUFOX_HEADLESS: bool = False

# Camoufox 内置的鼠标轨迹人类化。
CAMOUFOX_HUMANIZE: bool = True

# 根据当前出口 IP 自动匹配语言、时区、经纬度和 WebRTC IP。
CAMOUFOX_GEOIP: bool = True

# 显式语言；留空时由 CAMOUFOX_GEOIP 自动推断。
CAMOUFOX_LOCALE: str = ""

# 指纹可随机使用的桌面系统，逗号分隔。可选 windows,macos,linux。
CAMOUFOX_OS_CHOICES: str = "windows,macos"

# 是否使用本项目传入/代理池抽取的代理。
CAMOUFOX_USE_PROXY: bool = True

# 持久化用户目录；留空时使用临时上下文。
CAMOUFOX_USER_DATA_DIR: str = ""

# Camoufox binary 目录（包含 camoufox.exe）。留空时使用平台默认安装。
# Windows 空间不足时可把官方发布包解压到 D:/CamoufoxRuntime/camoufox。
CAMOUFOX_CACHE_DIR: str = ""

# 页面和元素默认超时，秒。
CAMOUFOX_TIMEOUT: int = 90

# 调试时保留浏览器不自动关闭。
CAMOUFOX_KEEP_BROWSER_OPEN: bool = False

# 是否阻止图片资源；注册流程默认关闭，避免页面行为差异。
CAMOUFOX_BLOCK_IMAGES: bool = False

# 是否启用 Firefox 磁盘/页面缓存。
CAMOUFOX_ENABLE_CACHE: bool = True

# Camoufox 附加 Firefox 启动参数。
CAMOUFOX_EXTRA_ARGS: list = []


apply_env_overrides(globals(), {
    "CAMOUFOX_HEADLESS": "bool",
    "CAMOUFOX_HUMANIZE": "bool",
    "CAMOUFOX_GEOIP": "bool",
    "CAMOUFOX_LOCALE": "str",
    "CAMOUFOX_OS_CHOICES": "str",
    "CAMOUFOX_USE_PROXY": "bool",
    "CAMOUFOX_USER_DATA_DIR": "str",
    "CAMOUFOX_CACHE_DIR": "str",
    "CAMOUFOX_TIMEOUT": "int",
    "CAMOUFOX_KEEP_BROWSER_OPEN": "bool",
    "CAMOUFOX_BLOCK_IMAGES": "bool",
    "CAMOUFOX_ENABLE_CACHE": "bool",
})
