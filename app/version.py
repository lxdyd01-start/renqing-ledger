"""应用信息与关于页面内容。"""
from __future__ import annotations

APP_NAME = "人情帐"
APP_VERSION = "1.1.1"
APP_RELEASE_DATE = "2026-12-18"
APP_INTRO = "家庭往来人情账本"
DEVELOPER = "爱星仔"
CONTACT_EMAIL = "lxdyd01@gmail.com"
CONTACT_QQ = "4566317"
HOMEPAGE = "https://github.com/lxdyd01-start/renqing-ledger"
LICENSE_TEXT = "仅供家庭个人使用！"
SUPPORT_CHANNEL = "微信"
SUPPORT_QR_URL = "/static/support/wechat-pay.png"

PRIVACY_POINTS = (
    "账本数据只保存在当前设备，不上传云端。",
    "导入、导出和备份都由你主动操作。",
    "微信支持二维码保存在程序本地，不加载外部统计或追踪代码。",
)

CHANGELOG = (
    "修复 Android 12 上设置、关于、备份等弹出抽屉无法上下滚动的问题。",
    "手机优先界面：底部导航、底部操作抽屉和卡片列表。",
    "记账更顺手：常用金额、事由标签、快速查看与再记一笔。",
    "导入改成四步向导，并识别重复文件；导出支持实时筛选。",
    "新增备份恢复中心：手动备份长期保留，可下载、恢复或自行删除。",
    "修正历史导入重复事件名，手工送出会同步建立事件。",
    "新增大字号、最近记账、默认密码提醒和会话安全设置。",
)
