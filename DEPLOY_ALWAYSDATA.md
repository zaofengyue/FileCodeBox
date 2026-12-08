# Alwaysdata 部署指南（预编译前端版）

本发布包已包含预编译好的 `themes/2024` 前端文件，**无需在 Alwaysdata 上安装 Node.js 或编译前端**，适配 `0.25C / 256MB 内存 / 1GB 硬盘` 免费套餐。

## 1. 上传并解压

通过 SSH 登录 Alwaysdata，下载 Release 中的 `.tar.gz` 压缩包并解压（或直接 SFTP 上传解压）：

```bash
mkdir -p ~/www/filecodebox
cd ~/www/filecodebox
tar -xzf filecodebox-alwaysdata-*.tar.gz
chmod +x alwaysdata_start.sh
```

## 2. 创建 Python 虚拟环境并安装依赖

使用 `--no-cache-dir` 避免占满内存与硬盘：

```bash
cd ~/www/filecodebox
python3 -m venv .venv
source .venv/bin/activate
pip install --no-cache-dir --upgrade pip
pip install --no-cache-dir -r requirements.txt
```

> 依赖包含 `aioboto3`（支持 Cloudflare R2 / S3）与 `aiohttp`（支持 pCloud 等 WebDAV），完整安装约占 90MB 硬盘。

## 3. 在 Alwaysdata 面板配置网站

登录 Alwaysdata 管理面板 → **Web** → **Sites** → **Add a site**（或编辑已有站点）：

- **Addresses**：填写你的 Alwaysdata 免费域名或自定义域名
- **Type**：选择 **User program**
- **Command**：
  ```text
  /home/<你的用户名>/www/filecodebox/alwaysdata_start.sh
  ```
- **Working directory**：
  ```text
  /home/<你的用户名>/www/filecodebox
  ```

保存并重启站点后，访问域名进入 `/setup` 完成管理员密码初始化。

## 4. 存储配置建议（Cloudflare R2 / pCloud WebDAV）

由于免费套餐硬盘为 1GB、内存为 256MB，建议在后台「系统设置」中配置外部存储：

- **首选 Cloudflare R2（S3 兼容，速度快、免下行流量费、不占 Alwaysdata 带宽）**
  - 存储引擎选择：`s3`
  - Endpoint URL：`https://<你的AccountID>.r2.cloudflarestorage.com`
  - Region：`auto`
  - **S3 代理（`s3_proxy`）**：建议保持关闭（`0`），下载直接走 R2 链接，省内存省流量。
- **备选 pCloud（WebDAV）**
  - 存储引擎选择：`webdav`
  - WebDAV URL：`https://webdav.pcloud.com`（欧洲区为 `https://ewebdav.pcloud.com`）
  - 填写 pCloud 账号密码即可。

---

## 5. VPS 一键部署（无需 Docker）

适用于 Debian / Ubuntu / CentOS / Rocky Linux 等常见 Linux VPS，脚本会自动下载最新预编译 Release 包、创建 Python 虚拟环境并配置 `systemd` 后台常驻服务：

```bash
# 默认端口 12345 安装或升级（升级保留 /opt/filecodebox/data 数据）
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash

# 自定义端口（例如 8080）
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo PORT=8080 bash

# 卸载服务（保留 data/ 目录防误删）
curl -fsSL https://raw.githubusercontent.com/zaofengyue/FileCodeBox/main/install_vps.sh | sudo bash -s -- uninstall
```

---

## 6. Docker 镜像部署（GHCR 自动构建）

每次推送 `main` 分支或 `v*` 标签，GitHub Actions 会自动构建 `linux/amd64` 和 `linux/arm64` 双架构镜像并推送到 GHCR：

```bash
docker run -d --restart unless-stopped \
  -p 12345:12345 \
  -v ./data:/app/data \
  -e APP_ENV=production \
  -e LOG_LEVEL=warning \
  --name filecodebox \
  ghcr.io/zaofengyue/filecodebox:latest
```
