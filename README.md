# 🐾 GPU Viewer

> 一款轻量级、跨平台（Windows / macOS）的本地 Python 网页显卡监控看板，支持 **账号 + 密码** 与 **SSH 私钥** 直连多台远程 Linux 服务器，远程零部署，采用温暖明亮的 Claude 手账贴纸风 UI。

---

## ✨ 核心特性

- **免折腾 SSH 密钥，开箱即用**：原生支持 **账号 + 密码** 直连（完美适配 AutoDL 等平台提供的 `ssh -p 端口 root@域名` + 密码），同时支持 SSH 私钥认证（含私钥密码）。
- **AutoDL 命令一键解析 & 本机 SSH Config 导入**：
  - 支持直接粘贴 `ssh -p 38123 root@connect.bjb1.seetacloud.com` 自动拆分主机、端口与用户名；
  - 支持首次启动自动扫描或网页端一键导入本机 `~/.ssh/config` 中的服务器配置。
- **远程服务器零部署**：无需在远程服务器上安装任何客户端或 Python 包，仅通过 SSH 调用系统自带的 `nvidia-smi`、`ps` 与 `/proc` 采集数据。
- **全景监控指标**：
  - **单卡详情**：GPU 编号、型号、显存占用（已用 / 总量 + 进度条）、核心利用率、温度、实时功耗 / 功耗上限、状态标签（空闲 / 轻度 / 高负载 / 高温）；
  - **「谁在跑」进程追踪**：展示每张显卡上的进程用户名、PID、单进程占用显存及运行命令摘要；
  - **宿主机资源**：一并采集并展示 CPU 利用率、内存占用与磁盘剩余空间。
- **贴心交互与提醒**：
  - 支持按分组筛选、「仅看有空闲卡」过滤与关键字搜索；
  - 支持自动刷新频率切换（5s / 10s / 30s / 手动）、暂停与立即刷新；
  - 支持自定义空闲 / 高负载 / 高温判定阈值，以及发现空闲 GPU 时的 **浏览器桌面通知 + 轻柔提示音** 开关。
- **温暖卡通亮色画风**：采用暖米白底色 + 陶土橘强调色的手账贴纸卡片风格，内置本地 `.woff2` 兜底字体，纯静态前端零 Node.js 构建依赖。

---

## 🚀 快速开始

### 环境要求
- 本地电脑安装 **Python 3.9+**（Windows / macOS 均可）
- 唯一第三方依赖：`paramiko`（启动脚本会自动检测并安装）

### Windows
1. 下载或克隆本仓库到本地。
2. 直接双击运行 [`启动_Windows.bat`](启动_Windows.bat)。
3. 脚本会自动检测 Python 环境与 `paramiko` 依赖，启动本地服务并自动打开浏览器访问 `http://127.0.0.1:8765`。

### macOS
1. 下载或克隆本仓库到本地。
2. 首次运行请在终端赋予脚本可执行权限：
   ```bash
   chmod +x 启动_macOS.command
   ```
3. 双击 [`启动_macOS.command`](启动_macOS.command)，自动检查依赖并打开浏览器访问 `http://127.0.0.1:8765`。

### 手动运行（通用）
```bash
pip install -r requirements.txt
python app.py
```
启动后在浏览器打开 `http://127.0.0.1:8765` 即可使用。如需指定端口：
```bash
python app.py --port 8765
```

---

## ⚙️ 服务器配置方式

1. **网页端可视化配置（推荐）**：
   - 点击右上角 **「➕ 添加服务器」**，粘贴 AutoDL 的 SSH 连接命令一键解析，或手动填写服务器名称、分组、IP/域名、端口、用户名及密码/私钥路径；
   - 点击右上角 **「📂 导入 SSH」**，可直接扫描本机 `~/.ssh/config` 批量勾选导入。
2. **配置文件直接编辑**：
   - 所有配置会自动保存在本地 `servers.json`（格式可参考 [`servers.example.json`](servers.example.json)），支持直接用文本编辑器查看与修改。

---

## 📁 项目结构

```text
GPU-Viewer/
├── app.py                   # 本地 Web 服务入口（ThreadingHTTPServer）与 REST API
├── ssh_monitor.py           # Paramiko SSH 连接池、nvidia-smi/宿主机解析与 ~/.ssh/config 解析
├── web/
│   ├── index.html           # 看板主页面
│   ├── style.css            # Claude 暖亮贴纸风样式表
│   ├── app.js               # 前端交互、定时轮询、通知与提示音逻辑
│   └── fonts/               # 本地兜底字体（.woff2）
├── tests/                   # 后端单元测试与 Playwright E2E 测试
├── API_CONTRACT.md          # HTTP API 接口约定文档
├── servers.example.json     # 服务器配置模板
├── requirements.txt         # Python 依赖（paramiko）
├── 启动_Windows.bat          # Windows 一键启动脚本
├── 启动_macOS.command        # macOS 一键启动脚本
├── 头像.jpg                  # 顶部导航栏默认头像素材
└── .gitignore               # 忽略本地 servers.json 与缓存文件
```

---

## 🔒 安全说明

- Web 服务默认仅绑定 `127.0.0.1`（仅本机可访问），不对外网暴露。
- 本地服务器配置与密码仅保存在本地 `servers.json` 中，已在 `.gitignore` 中默认忽略，不会被提交到 Git 仓库。

---

## 🧪 运行测试（开发者）

```bash
python -m unittest tests.test_backend -v
```

---

## 📄 License

本项目采用 [MIT](https://opensource.org/licenses/MIT) 协议开源。
