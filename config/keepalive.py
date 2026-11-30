# -*- coding: utf-8 -*-
"""后台账号保活配置。

保活会周期性把未归档账号加入现有查活队列，查活成功后自动保存最新 AT。
默认关闭，避免升级后在未配置网络出口的环境里突然发起批量请求；可在 WebUI
配置页或 .env 中开启。
"""
from config.env_loader import apply_env_overrides


KEEPALIVE_ENABLED: bool = False
# 两次全量保活之间的间隔，最小 300 秒（5 分钟）。默认每天一次。
KEEPALIVE_INTERVAL_SECONDS: int = 86400
# WebUI 启动后首次执行前等待，给配置热加载和代理服务留出时间。
KEEPALIVE_INITIAL_DELAY_SECONDS: int = 30
# 是否包含已归档账号；归档账号默认跳过。
KEEPALIVE_INCLUDE_ARCHIVED: bool = False


apply_env_overrides(globals(), {
    "KEEPALIVE_ENABLED": "bool",
    "KEEPALIVE_INTERVAL_SECONDS": "int",
    "KEEPALIVE_INITIAL_DELAY_SECONDS": "int",
    "KEEPALIVE_INCLUDE_ARCHIVED": "bool",
})

KEEPALIVE_INTERVAL_SECONDS = max(300, int(KEEPALIVE_INTERVAL_SECONDS or 86400))
KEEPALIVE_INITIAL_DELAY_SECONDS = max(0, int(KEEPALIVE_INITIAL_DELAY_SECONDS or 0))
