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

脚本会：装到 `/opt/emby-panel`、注册 systemd 服务、开机自启、立刻启动，并打印访问地址。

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
2. **用不到就关闭注册通道**：设置页「注册通道」关掉，只留邀请码由你临时打开。
3. **强烈建议上 HTTPS**：HTTP 明文传输，面板密码会以明文经过运营商和中间节点。
   - 有域名：用 [deploy/Caddyfile.example](Caddyfile.example) 跑 Caddy，自动申请免费证书（需映射 80/443）。
   - 没域名：用下面的 Cloudflare Tunnel 方案，自带 HTTPS。
4. **定期升级**：面板代码在 `emby-panel/`，更新就是覆盖文件后 `systemctl restart emby-panel`。
5. 建议改掉默认端口 8097 → 28097 之类，减少被扫描。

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

把新版 `emby-panel` 目录传到小主机，在**新版目录**里执行：

```bash
sudo sh deploy/upgrade.sh
```

脚本会：备份旧程序到 `/opt/emby-panel.bak-时间戳` → 覆盖程序文件 → **保留 `data/`** → 重启服务。

回滚：

```bash
systemctl stop emby-panel
cp -r /opt/emby-panel.bak-<时间戳>/* /opt/emby-panel/
systemctl start emby-panel
```

升级后打开「设置 → 连接诊断」，能看到 TCP、公开接口、API Key、用户列表每一步的耗时与结果，
以后排查连不上/加载慢的问题一眼就能定位。
