# 公网部署指南：任何网络都能打开面板

目标：**手机 4G/5G、公司电脑、朋友家……只要能上网就能打开面板。**

---

## 架构

```
你的设备（任何网络）──▶ 公网 IP:28097 ──▶ 路由器端口映射 ──▶ 小主机 8097（面板）──▶ Emby API
                                  或 Cloudflare Tunnel（不需要公网 IP）
```

面板要和 Emby 跑在**同一台常开的小主机**上，这样它访问 Emby 用 `127.0.0.1:8096`，不依赖 Emby 对外暴露。

---

## 第 1 步：部署到小主机

把 `emby-panel` 整个目录拷到小主机（U 盘、文件管理器、`scp` 都行）：

```bash
# 在电脑上执行（把地址换成你小主机的 IP）
scp -r emby-panel root@192.168.1.10:/root/
```

登录小主机后一键安装：

```bash
ssh root@192.168.1.10
cd /root/emby-panel
sudo sh deploy/install.sh
```

脚本会：预检 Python 3.8+、必需文件与后端语法，装到 `/opt/emby-panel`、注册 systemd 服务、开机自启，核验服务运行状态后打印访问地址。源目录与安装目录必须独立，不得相同或互相嵌套。

> **OpenWrt 软路由没有 systemd**：用 `nohup python3 emby_panel.py --host 0.0.0.0 --port 8097 &`，
> 或写成 procd 服务；python3 用 `opkg install python3` 安装。

验证：

```bash
curl -s http://127.0.0.1:8097/api/session
# {"authed": false, "needs_setup": true, ...}
```

## 第 2 步：首次配置（必须）

浏览器打开 `http://小主机IP:8097`：

1. **设置面板登录密码**（公网暴露前必须做，否则等于把 Emby 管理员权限交给全网）
2. 设置页填 Emby 地址：**`http://127.0.0.1:8096`**（面板和 Emby 同机时）和 API Key
3. 点「测试连接」→ 保存

### v1.3.0 用户自助入口

用户打开 `https://你的面板地址/#/account`，或从登录、注册页进入「用户账号中心」，使用自己的 Emby 用户名和密码查看到期、配额、提醒、兑换续期码及修改密码。管理员面板登录与用户自助登录互相独立。

管理员在「用户管理」设置并发上限、续期和生成续期码，在「设置 → 到期提醒 / 通知」配置提醒与可选 HTTPS Webhook。将含欢迎语、Emby 地址及客户端链接的邀请码交给用户后，注册页会显示对应引导。

## 第 3 步：路由器端口映射

登录家里路由器，找到「端口转发 / 虚拟服务器 / NAT」：

| 外网端口 | 内网 IP | 内网端口 | 协议 |
| --- | --- | --- | --- |
| `28097`（建议用高位端口） | 小主机的局域网 IP（如 `192.168.1.10`） | `8097` | TCP |

- **不要映射 80 和 443**（家宽运营商普遍封禁，除非你要配 HTTPS），映射 28097 这类高位端口。
- 小主机 IP 最好在路由器里固定（DHCP 静态绑定），否则重启换 IP 映射就失效。
- 测试：手机关掉 WiFi 用流量访问 `http://公网IP:28097`。

## 第 4 步：DDNS（公网 IP 会变）

家宽公网 IP 一般几天变一次。在路由器里开 DDNS（多数路由器自带，或填 Cloudflare / 花生壳 / dynv6 的域名），
之后用 `http://yourname.xxx:28097` 访问，IP 变了会自动更新。

## 第 5 步：安全加固（务必做）

公网暴露 = 全世界都能扫描到你的端口，所以：

1. **面板密码必须强**（12 位以上、字母+数字+符号），它是唯一一道门。
2. **按需开放注册**：设置页可关闭注册通道；邀请码可以带欢迎说明、服务器地址及客户端链接。
3. **保护用户自助入口**：用户账号中心使用 Emby 凭据登录；管理员创建的随机密码只在生成后显示一次，请用可信方式交付。
4. **强烈建议上 HTTPS**：HTTP 明文传输，面板密码会以明文经过运营商和中间节点。
   - 有域名：用 [deploy/Caddyfile.example](Caddyfile.example) 跑 Caddy，自动申请免费证书（需映射 80/443）。
   - 没域名：用下面的 Cloudflare Tunnel 方案，自带 HTTPS。
5. **Webhook 按密钥管理**：仅配置可信 HTTPS 接收端；设置 API 不会回显 URL，留空保存其他提醒项不会覆盖原值，需勾选清除才能删除。
6. **定期升级**：面板代码在 `emby-panel/`，用包内 `deploy/upgrade.sh` 保留 `data/` 并更新程序（包含 `admin_features.py`）。
7. 建议改掉默认端口 8097 → 28097 之类，减少被扫描。

## 备选方案：Cloudflare Tunnel（不需要公网 IP，自带 HTTPS）

如果嫌端口映射麻烦，或者运营商给的是 CGNAT，用 Tunnel 更安全（不开放任何入站端口）：

```bash
# 小主机上（需要域名托管在 Cloudflare）
curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o /usr/local/bin/cloudflared
chmod +x /usr/local/bin/cloudflared
cloudflared tunnel login
cloudflared tunnel create emby-panel
cloudflared tunnel route dns emby-panel panel.你的域名.com
```

`~/.cloudflared/config.yml`：

```yaml
tunnel: <tunnel-id>
credentials-file: /root/.cloudflared/<tunnel-id>.json
ingress:
  - hostname: panel.你的域名.com
    service: http://127.0.0.1:8097
  - service: http_status:404
```

```bash
cloudflared service install   # 注册成系统服务、开机自启
```

之后用 `https://panel.你的域名.com` 访问，任何网络都行，且有自动 HTTPS。

## 有 VPS 也可以

- **面板部署在 VPS**：需要 VPS 能访问你家 Emby（Emby 也要暴露或走隧道），链路长、多一跳，不推荐。
- **VPS 只做中转**：小主机装 frp 客户端、VPS 跑 frps，把面板端口映射出来，用 VPS 的 IP:端口访问。
  - 优点：不暴露家里 IP；缺点：多维护一个服务。

## 常见问题

**外网打不开，局域网正常**
1. 路由器 WAN 口 IP 和 `https://ip.sb` 查到的公网 IP 不一致 → 运营商 CGNAT，端口映射无效，改用 Cloudflare Tunnel。
2. 小主机防火墙放行：`ufw allow 8097/tcp`（Debian/Ubuntu）或 `iptables -I INPUT -p tcp --dport 8097 -j ACCEPT`。
3. 路由器映射的内网 IP 写错，或小主机 DHCP 换了 IP。
4. 运营商封了端口：换成 28097、58097 这类高位端口再试。

**面板能开，但「测试连接」失败**
- Emby 地址填 `http://127.0.0.1:8096`（同机）或 Emby 所在机器的局域网 IP；
- HTTPS 自签证书：设置页关掉「校验 HTTPS 证书」；
- API Key 是否复制完整（Emby 后台 → 高级 → API 密钥）。

**页面一直转圈 / 加载特别慢（v1.1 已修复）**
v1.1 起：请求超时从 25 秒降到 8 秒、概览 6 个接口并行请求、媒体数/媒体库/活动日志加缓存、
前端 20 秒超时并支持切页取消，Emby 连不上时会 **8 秒内给出明确错误**。
打开「设置 → 连接诊断」可以看到每一步的耗时和失败原因（TCP、公开接口、API Key、用户列表）。
升级见下面「升级到新版」。

**想只让指定 IP 访问**
- 路由器/防火墙加白名单，或 Caddy 里加 `basicauth`（见 Caddyfile.example）。

**手机流量能开、公司网络打不开**
- 公司网络可能封高位端口，换 443（配合 Caddy HTTPS）或者用 Cloudflare Tunnel 的 443。

---

## 升级到新版（不影响数据）

把完整新版 `emby-panel` 目录传到小主机的独立位置，例如 `/root/emby-panel-v1.3.0`。不要直接覆盖 `/opt/emby-panel` 后原地运行升级，也不要把新版放在安装目录的 `public/` 或 `data/` 中。在**新版目录**里执行：

```bash
sudo sh deploy/upgrade.sh
# 自定义安装目录时：
# sudo env APP_DIR=/实际安装目录 sh deploy/upgrade.sh
```

脚本会依次执行：

1. 解析源、目标真实路径，拒绝相同或互相嵌套的目录；检查新版必需文件可读及后端语法。
2. 在安装目录的临时目录完整暂存新版；任何复制失败都会退出，现有程序尚未替换。
3. 将旧程序备份到 `/opt/emby-panel.bak-时间戳.随机后缀`，不备份或修改 `data/`；备份失败会停止更新。
4. 替换程序文件，先移动旧 `public/` 再移入完整新目录；新目录移入失败会尝试恢复旧页面，并明确报告错误。
5. 重启已有 systemd 服务并核验运行状态。没有对应服务时，只报告文件更新完成，必须手动重启和检查。

文件替换或重启失败时，脚本不会报告启动成功；请按输出中的备份路径恢复程序。此升级过程不是整个程序目录的原子切换，更新期间请避免操作面板。`data/` 始终保留，程序备份不代替独立的数据备份。

回滚：

```bash
# 替换成升级脚本实际输出的备份目录：
BACKUP_DIR=/opt/emby-panel.bak-实际时间戳和后缀
systemctl stop emby-panel
cp -R "$BACKUP_DIR/." /opt/emby-panel/
systemctl start emby-panel
systemctl is-active emby-panel
```

升级后打开「设置 → 连接诊断」，能看到 TCP、公开接口、API Key、用户列表每一步的耗时与结果，
以后排查连不上/加载慢的问题一眼就能定位。

### 本轮检查范围

功能检查包含全流程 Mock Emby 回归、续期与通知专项，以及前端静态 QA；实际通过项数以当次测试输出为准。安装与升级脚本本轮完成静态审查，尚未在目标 Linux/systemd 主机执行演练；性能测试结果单独记录。部署后还需核对 `systemctl is-active emby-panel`、`/api/session`、管理员登录、用户自助入口及 Emby 连接诊断。

---

## 多线路网关与在线收银台的端口规划

v2.0 起，播放器不再直连 Emby，而是连到面板的线路端口，由网关做黑白名单与设备上限判定。
需要放行的端口：

| 端口 | 用途 | 是否可公网 |
| --- | --- | --- |
| 8097 | 管理面板（含公开收银台 `/#/shop`、用户中心 `/#/account`） | 建议只内网，或套 HTTPS 反代 |
| 8091-8095 | 线路入口（播放器填这个） | 是，建议套 HTTPS |
| 8096 | Emby 本体 | **建议只允许本机 / 回环**，不再对外 |

防火墙示例（ufw）：

```bash
sudo ufw allow 8091:8095/tcp
sudo ufw allow 443/tcp
# 不要再放行 8096
```

### 线路与 Caddy 的配合

线路端口是纯 HTTP 反代，推荐外面再套一层 Caddy 做 TLS，Caddyfile 增加：

```
line1.example.com {
    reverse_proxy 127.0.0.1:8091
}
line2.example.com {
    reverse_proxy 127.0.0.1:8092
}
```

这样播放器地址填 `https://line1.example.com`，面板里仍是 `8091`。
Caddy 默认会透传 `Range` 与 `X-Emby-*` 头，拖动进度条不受影响。

### 在线支付回调

易支付的异步回调需要公网可达，默认地址是：

```
https://panel.example.com/api/pay/notify
```

在「计费中心 → 收款设置」里可以手动覆盖；该接口**跳过 CSRF 校验**（第三方回调不带自定义头），
但会强制做 MD5 验签与金额校验。若用反代，请确认不要改写 `Content-Type` 与请求体。

### 备份要连播放历史一起备份

v2.1 起播放历史单独存放，`data/` 下有三个必要文件：

```
data/config.json        Emby 地址 / API Key / 面板密码
data/state.json         邀请码 / 配额 / 拦截记录 / 设备台账
data/history.ndjson     播放历史（一行一条，只追加）
data/billing.json       套餐 / 订单 / 卡密
```

```bash
# 每天一次，保留最近 7 份
cd /opt/emby-panel && tar czf /backup/emby-data-$(date +%F).tar.gz data/
```

只备份 `state.json` 会丢播放历史，统计与配额记录都会对不上。

### 加人时怎么调

「设置 → 容量与性能」改预期账号规模即可，人越多巡检间隔会自动放宽
（600 人 45 秒、1000 人 60 秒、2000 人 90 秒）。同时把「播放历史保留条数」
按人数上调：600 人 6 万条、1500 人 12 万条。

面板自身已开启 gzip、ETag 与 HTTP/1.1 长连接；放在 Caddy 后面时不必重复配置压缩，
但建议开启 HTTP/2（Caddy 默认已开）。上千人时确认 `data/` 在 SSD 上。

升级到 v2.1 后首次启动会自动把旧 `state.json` 里的历史迁移到 `history.ndjson`，
日志会打印「已迁移 N 条播放历史」；迁移完成后 `state.json` 明显变小属正常现象。
