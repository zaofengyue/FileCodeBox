<div align="center">

# FileCodeBox（Alwaysdata / 无 Docker VPS / GHCR 适配版）

### 像取快递一样取文件

基于 [vastsa/FileCodeBox](https://github.com/vastsa/FileCodeBox) 构建的轻量、自托管文件与文本分享工具。无需注册，上传后获得取件码，对方输入即可取件。

本仓库在保留原版全部功能与存储后端（本地、S3/R2、WebDAV、OneDrive、OpenDAL、MCP）的基础上，新增：
- **Alwaysdata 预编译发布包**：GitHub Actions 自动编译前端 `themes/2024` 并打包 Release。
- **VPS 无 Docker 一键脚本**：基于 `Python venv + systemd`，一条命令完成安装、升级与开机自启。
- **GHCR 双架构 Docker 镜像**：自动构建 `linux/amd64` 与 `linux/arm64` 镜像至 `ghcr.io/zaofengyue/filecodebox`。

</div>

---

## 方式一：Alwaysdata 虚拟主机部署（预编译 Release）

Release 压缩包已内置预编译好的 `themes/2024` 前端文件，**无需在 Alwaysdata 上安装 Node.js 或编译前端**。

1. SSH 登录 Alwaysdata，下载最新 Release 并解压：
   ```bash
   mkdir -p ~/www/filecodebox && cd ~/www/filecodebox
   curl -fL "$(curl -fsSL https://api.github.com/repos/zaofengyue/FileCodeBox/releases/latest | grep -oE '"browser_download_url":[[:space:]]*"[^"]+\.tar\.gz"' | head -n1 | cut -d'"' -f4)" -o filecodebox.tar.gz
   tar -xzf filecodebox.tar.gz && rm -f filecodebox.tar.gz
   chmod +x alwaysdata_start.sh
   ```

2. 创建 Python 虚拟环境并安装依赖（需 Python >= 3.10，若 `python3 -V` 版本较低可在面板 **Environment → Python** 切换为 3.12）：
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install --no-cache-dir --upgrade pip
   pip install --no-cache-dir -r requirements.txt
   ```

3. 在 Alwaysdata 管理面板 → **Web → Sites** 中配置站点：
   - **Type**：选择 `User program`
   - **Command**：`/home/<你的用户名>/www/filecodebox/alwaysdata_start.sh`
   - **Working directory**：`/home/<你的用户名>/www/filecodebox`

4. 保存重启后，访问域名进入 `/setup` 完成管理员初始化。

---

## 方式二：VPS 一键部署（无需 Docker）

适用于 Debian / Ubuntu / CentOS / Rocky Linux 等常见 Linux VPS。脚本会自动安装 Python 环境、下载最新预编译 Release、配置 `systemd` 后台常驻，升级时自动保留 `/opt/filecodebox/data` 数据目录：

```bash
# 默认端口 12345 安装或升级
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash

# 自定义端口（例如 8080，后续无参执行升级时会自动保留该端口）
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo env PORT=8080 bash

# 卸载服务（保留 /opt/filecodebox/data 数据防误删）
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash -s -- uninstall
```

常用运维命令：
```bash
systemctl status filecodebox        # 查看运行状态
systemctl restart filecodebox       # 重启服务
journalctl -u filecodebox -f        # 查看实时日志
```

---

## 方式三：Docker 部署（GHCR 镜像）

支持 `linux/amd64` 与 `linux/arm64`：

```bash
docker run -d --restart unless-stopped \
  -p 12345:12345 \
  -v ./data:/app/data \
  -e APP_ENV=production \
  -e LOG_LEVEL=warning \
  --log-opt max-size=10m \
  --log-opt max-file=3 \
  --name filecodebox \
  ghcr.io/zaofengyue/filecodebox:latest
```

---

## 存储配置建议（Cloudflare R2 / pCloud WebDAV）

所有持久化配置与 SQLite 数据库均位于 `data/filecodebox.db`。在硬盘较小（如 Alwaysdata 1GB）或服务器出站流量较贵（如 GCP）的环境下，建议在后台「系统设置」中接入外部存储：

- **Cloudflare R2（推荐，S3 兼容、每月 10GB 免费且免下行流量费）**
  - 存储引擎：`s3`
  - Endpoint URL：`https://<你的AccountID>.r2.cloudflarestorage.com`
  - Region：`auto`
  - **S3 代理（`s3_proxy`）**：保持关闭（`0`），下载直接走 R2 链接，省服务器内存与带宽。
- **pCloud（WebDAV）**
  - 存储引擎：`webdav`
  - WebDAV URL：`https://webdav.pcloud.com`（欧洲区为 `https://ewebdav.pcloud.com`）
  - **WebDAV 根目录（`webdav_root_path`）**：默认 `filebox_storage`（v2.9.5 起正式生效；若从旧版升级，请先把网盘根目录下原有的 `share` 文件夹移入 `filebox_storage/`，或将此项留空）。
  - 填写 pCloud 账号密码即可；建议开启分片上传（v2.9.4 起默认开启）以避开虚拟主机单次大请求中断。
  - **注意**：`webdav_proxy` 开关对 WebDAV 无效（为避免暴露网盘认证凭据，WebDAV 始终经服务器代理下载）。
- **其他网盘**：可配合 AList / OpenList 挂载阿里云盘、夸克、百度网盘等，通过 WebDAV 接入。
- **可选后端说明**：默认依赖不包含 OneDrive / OpenDAL 所需包；如需使用请自行安装 `msal` + `Office365-REST-Python-Client` 或 `opendal`。

> **重要说明**：
> - **过期策略**：自 v2.9.5 起统一为「有效期与取件次数先到先失效」（按次数分享同时受默认 24 小时有效期约束）。
> - **Cloudflare CDN 限流**：若站点套了 Cloudflare 代理，请在后台 `trusted_proxies` 中填入 Cloudflare IP 段，避免同一节点用户共用限流配额。
> - **本地源码运行**：仓库不包含前端产物（`themes/` 在 `.gitignore` 中），本地运行 `python main.py` 前请先从 Release 包解压 `themes/2024` 到项目根目录。

---


## 致谢与协议

- 上游原项目：[vastsa/FileCodeBox](https://github.com/vastsa/FileCodeBox) · [官方文档](https://fcb-docs.aiuo.net/) · [前端源码](https://github.com/vastsa/FileCodeBoxFronted)
- 开源协议：[LGPL-3.0](./LICENSE)
- 免责声明：本项目仅供合法的文件与文本分享场景使用，请勿上传、存储或传播违法、侵权或未经授权的内容。
