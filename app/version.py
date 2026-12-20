"""应用信息与关于页面内容。"""
from __future__ import annotations

APP_NAME = "家庭随礼帐簿"
APP_VERSION = "1.2.0"
APP_RELEASE_DATE = "2026-12-20"
APP_INTRO = "家里的人情往来，随手记清楚"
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
    "正式更名为家庭随礼帐簿，首页升级为家庭账本封面和收礼、随礼总览。",
    "事件页分为我家收礼与日常随礼，显示单笔最高、最低、平均及总额，并支持时间筛选。",
    "登录时可在密码框直接按回车进入；新密码不再限制位数。",
    "亲友卡片改用“我多随了 / 他多送了 / 持平”短标签，名单显示更完整。",
    "修复 Android 12 上设置、关于、备份等弹出抽屉无法上下滚动的问题。",
    "适配安卓系统大字号，避免金额断行、页签换行和顶部内容遮挡。",
    "简化首页标题，礼金金额与茶钱改为同排 5:2 录入。",
)
