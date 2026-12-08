# 部署指南

从 v2.0 起，部署文档统一维护在 **[`deploy/DEPLOY.md`](deploy/DEPLOY.md)**（安装、升级、端口规划、Caddy 反代、支付回调、备份与扩容）。

快速索引：

| 需求 | 位置 |
| --- | --- |
| 全新安装 | [`deploy/install.sh`](deploy/install.sh) + [`deploy/DEPLOY.md`](deploy/DEPLOY.md) |
| 从 1.x 升级 | [`deploy/upgrade.sh`](deploy/upgrade.sh) |
| 端口规划（8097 面板 / 8091-8095 线路 / 8096 收银台） | [`deploy/DEPLOY.md`](deploy/DEPLOY.md) |
| systemd 服务 | [`deploy/emby-panel.service`](deploy/emby-panel.service) |
| 反代示例 | [`deploy/Caddyfile.example`](deploy/Caddyfile.example) |
| 版本变更说明 | [`RELEASE-2.1.0.md`](RELEASE-2.1.0.md)、[`RELEASE-2.0.0.md`](RELEASE-2.0.0.md) |
