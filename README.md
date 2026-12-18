# 人情帐 v1.1.1

一个手机优先、本地运行的家庭往来人情账本，用来记录红白喜事中的随礼往来：

- 我家办事，登记收到的礼金；
- 去别人家随礼，记录送出的礼金；
- 按亲友、事件和年份整理往来，数据只保存在本机。

项目主页：<https://github.com/lxdyd01-start/renqing-ledger>

## 主要功能

### 手机优先的记账体验

- 底部导航：概览、亲友、记一笔、事件、更多；
- 手机卡片式列表和底部详情抽屉，避免在小屏幕上操作多列表格；
- 常用金额、常用事由和固定保存按钮；
- 保存后可直接“查看这笔”或“再记一笔”；
- 首页显示最近记账和按年份往来；
- 支持大字号模式，方便长辈或远距离查看。

### 日常记账与查询

- “我家办事”登记来客礼金；
- “去别人家”记录送出礼金，并自动建立对应事件；
- 礼金和事件均可修改、删除；
- 亲友支持搜索、按往来笔数或差额排序、改名、合并和删除；
- 事件按年份整理，可筛选“我家办事 / 别人家”；
- 差额采用中性表述，例如“我家累计多送”，不把人情直接描述为欠款。

### Excel 导入

- 支持旧式 `.xls` 和 `.xlsx`；
- 四步导入向导：选文件、核对记录、处理疑点、确认入库；
- 自动识别重复文件，以及和现有账本完全相同的记录，默认跳过重复项目；
- 审核音同字不同的姓名，由用户决定是否归为同一户；
- 合计行、空白行和异常日期在预览阶段处理并给出提示；
- 支持恢复本程序导出的 `.xlsx`，保留事件归属、事件日期和事件备注；
- 入库前自动备份当前数据库。

### Excel 导出

- 常用筛选：姓名、场合、今年 / 去年 / 自定义日期；
- 更多筛选：事件、事件类型、来源、日期范围和金额范围；
- 筛选条件变化后实时统计匹配数量与金额；
- 导出四个工作表：礼金明细、亲友名录、事件列表、往来汇总；
- Android App 内保存到系统下载目录，电脑端通过浏览器下载。

### 备份与恢复

进入「更多 → 备份恢复」可以：

- 查看最近备份时间和当前备份状态；
- 立即创建手动备份；
- 下载备份文件到本机；
- 在恢复前核对备份中的礼金、办事和亲友数量；
- 恢复备份，并保留当前账号、密码和登录状态；
- 删除不再需要的手动备份。

备份规则：

- **自动备份**：导入、合并、删除亲友户或事件、清空等操作前自动创建，30 天后清理；
- **手动备份**：长期保留，不会被自动清理，可在备份中心自行删除；
- 恢复前会先保存当前状态，恢复后也会自动保存一份恢复后的状态；
- 恢复只替换亲友、事件和礼金数据，不覆盖当前账号密码。

### 账号与安全

- 默认管理员账号：`admin`
- 默认密码：`123456`
- 仍在使用初始密码时，登录后会提醒修改，也可以选择先跳过；
- 新密码至少 8 位；
- 修改密码后所有设备退出，需要用新密码重新登录；
- 登录会话默认 30 天过期；
- 同一地址 5 分钟内连续输错 5 次密码会暂时限制登录。

本项目是家庭局域网工具，不是公网级多用户系统。继续使用手机访问时，不要把 `8765` 端口直接映射到公网。

### 关于与支持

页面顶部提供“关于”入口，展示：

- 当前版本、开发者和主要更新记录；
- 数据隐私说明；
- 联系邮箱、QQ 和 GitHub 项目主页；
- 本地保存的微信支持二维码。

## 快速开始

需要 Python 3.10 或更高版本。

### Linux / macOS

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8765
```

### Windows

```powershell
py -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 0.0.0.0 --port 8765
```

启动后打开：<http://127.0.0.1:8765>

也可以运行桌面启动入口：

```bash
python run_desktop.py
```

`run_desktop.py` 会启动本地服务、打开默认浏览器，并在程序已经运行时直接打开现有页面。

首次启动会自动创建：

- `data/ledger.db`
- 默认管理员账号 `admin / 123456`
- `backups/` 备份目录

## 手机访问

电脑和手机连接同一个 WiFi 后，在手机浏览器打开：

```text
http://电脑的局域网IP:8765
```

查看电脑局域网 IP：

- Windows：`ipconfig`
- Linux / macOS：`ip addr` 或 `ifconfig`

如果手机无法访问，检查系统防火墙是否允许 `8765` 端口。浏览器中可以选择“添加到主屏幕”；Android 用户也可以使用云编译生成的 APK。

## 数据与隐私

- 所有业务数据保存在 `data/ledger.db`，数据库使用 SQLite；
- 备份保存在 `backups/`；
- `data/` 和 `backups/` 已被 `.gitignore` 排除，不会提交到 GitHub；
- 程序不上传账本数据，也不需要注册云端账号；
- 关于页面的微信支持二维码保存在程序本地，不会加载外部统计或追踪脚本。

同步或移交项目时，不要强制添加 `data/ledger.db`、数据库临时文件或任何备份文件。

## Excel 导入规则

1. 打开「更多 → 导入数据」；
2. 选择 `.xls` 或 `.xlsx` 文件并预览；
3. 核对记录数、送出合计和收到合计；
4. 查看是否与以前导入过的文件或现有账本重复；
5. 处理音同字不同的姓名；
6. 确认是否跳过重复记录；
7. 确认入库，系统会在写入前自动备份。

导入时：

- 茶钱计入礼金总额；
- 同名默认归到同一户，但每条礼金记录独立保留；
- “合计 / 总计 / 小计”等行会自动剔除；
- 缺少年份的日期会沿用上下文年份；
- 不能识别的行和日期会在“数据清洗提示”中列出。

## 开发与测试

技术栈：

- Python 3.10+
- FastAPI / Uvicorn
- SQLite
- openpyxl / xlrd
- pypinyin
- 原生 HTML、CSS、JavaScript、PWA
- Chaquopy（Android）
- PyInstaller（Windows）

运行自动测试：

```bash
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v
```

测试覆盖：

- 导出后恢复及事件元数据保留；
- 重复导入识别与默认跳过；
- 手工送出同步建立事件；
- 删除事件前自动备份；
- 手动备份、恢复与删除；
- 默认密码提醒状态、会话过期和改密退出；
- 事件日期同步、亲友改名和礼金方向校验；
- 最近记账排序；
- 关于页面版本号、开发者和本地二维码资源。

## 项目结构

```text
renqing-ledger/
├── app/
│   ├── main.py             # FastAPI 路由与接口
│   ├── db.py               # 数据库、会话、备份与恢复
│   ├── repository.py       # 业务逻辑与统计查询
│   ├── importer.py         # Excel 解析、重复内容指纹
│   ├── exporter.py         # Excel 导出与筛选
│   ├── naming.py           # 送出事件标题规范化
│   ├── version.py          # 版本信息与关于页内容
│   └── static/
│       ├── index.html      # 手机优先前端
│       ├── manifest.json   # PWA 配置
│       ├── sw.js           # Service Worker
│       ├── icon.svg        # 应用图标
│       └── support/        # 本地支持二维码
├── android/                # Android / Chaquopy 工程
├── tests/                  # 自动测试
├── .github/workflows/      # Windows 与 Android 云编译
├── data/                   # 本地数据库（不入库）
├── backups/                # 本地备份（不入库）
├── run_desktop.py          # Windows 桌面启动入口
├── gift_ledger.spec        # PyInstaller 配置
├── stop.bat                # 强制退出脚本
└── requirements.txt
```

## Windows 与 Android 打包

### Windows

`.github/workflows/build-exe.yml` 使用 `workflow_dispatch` 手动触发：

1. 打开 GitHub Actions；
2. 运行“打包 Windows exe”；
3. 下载 `gift_ledger-Windows` 构建产物；
4. 解压后运行 `gift_ledger.exe`。

### Android

`.github/workflows/build-android.yml` 使用 Chaquopy 将 Python 后端和静态页面打入 APK。运行前需要在仓库 Secrets 中配置：

- `KEYSTORE_BASE64`
- `KEYSTORE_PASSWORD`
- `KEY_ALIAS`
- `KEY_PASSWORD`

当前 Android 配置：

- `versionName = "1.1.1"`
- `versionCode = 3`
- `minSdk = 26`
- `targetSdk = 35`

## 版本记录

### v1.1.1

- 修复 Android 12 WebView 不支持 `dvh` 高度单位时，设置、关于、备份、详情等弹出抽屉无法上下滚动的问题；
- 为底部抽屉增加 `vh` 兼容高度、纵向触摸滚动和滚动边界控制；
- 同步发布 Windows 与 Android 更新包。

### v1.1.0

- 重构为手机优先界面，增加底部导航、详情抽屉和卡片列表；
- 增加金额快捷选择、常用事由、最近记账和大字号；
- 导入改为四步向导，支持重复文件识别和完整元数据恢复；
- 增加备份恢复中心，支持手动备份、下载、恢复和删除；
- 修正历史导入造成的重复事件名前缀；
- 手工送出同步建立事件；
- 增加默认密码提醒、会话有效期与登录限速；
- 增加关于页面、开发者信息和本地微信支持入口。

### v1.0

- 初始版本：日常记账、亲友管理、Excel 导入导出和本地备份。

## 关于与支持

- 开发者：爱星仔
- 邮箱：<lxdyd01@gmail.com>
- QQ：`4566317`
- 项目主页：<https://github.com/lxdyd01-start/renqing-ledger>

如果这个账本对你有帮助，可以在程序“关于”页面自愿通过微信支持后续维护。是否支持都不影响任何功能。

## 版权与许可

仅供家庭个人使用！
