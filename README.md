# 挂刀助手 · 云端采样版（GitHub Actions + Pages）

把「挂刀助手」的采样搬到 GitHub Actions：不需要自己的电脑或云主机一直开着，每 15 分钟跑一轮
`挂刀监控.py --once`，数据写回本仓库 `data/`，静态看板发到 GitHub Pages。
命中 S 级新标的时通过 Bark 推到手机。

## 目录

| 路径 | 说明 |
| --- | --- |
| `挂刀监控.py` | 与本地桌面版同源的采样脚本（Actions 版：鉴权常量改从 Secrets 读，`notify()` 增加 Bark 通道） |
| `config.json` | 与本地 2026-12-06 口径一致；只改了 `runtime.snapshot_dir="data"`、`snapshot_interval_minutes=0` |
| `events_extra.json` | 事件日历（Steamworks 自动同步会写回） |
| `price_history.csv` | 自有价格轨迹（脚本同目录） |
| `data/` | 每日快照 / 近失 / 漏斗 / 成交跟踪 / 近失跟踪 / 自检（脚本 `snapshot_dir`） |
| `build_site.py` | 用 `data/` 最新一轮生成 `docs/index.html` 与 `docs/state.json` |
| `docs/` | GitHub Pages 站点根目录（手机看板，只读，noindex） |
| `.github/workflows/sample.yml` | 采样任务：checkout → 采样 → 生成看板 → 提交回 main |

## 运行节奏

- `cron: "5-59/15 * * * *"`（UTC）＝ 北京时间全天 24 小时、每 15 分钟一轮（每小时 05/20/35/50 分，错开整点降低被延迟/丢弃概率）。
- GitHub 的定时任务不保证踩点，高负载时会延迟几分钟到十几分钟；`concurrency` 已设成串行，不会并发写数据。
- 跑完即 commit + push（`GITHUB_TOKEN`，`permissions: contents: write`）；看板由 `docs/` 发布。

## 需要的仓库 Secrets

| 名称 | 内容 |
| --- | --- |
| `SMIS_SIGN_KEY` | 原脚本里硬编码的站点签名 key（不在公开仓库明文放） |
| `SMIS_AUTH2` | 原脚本里硬编码的 Auth2 |
| `BARK_URL` | Bark App 首页的推送地址，形如 `https://api.day.app/xxxxxxxx`（末尾可不带 `/`） |

## 推送规则

- 只有 `config.json` 的 `rules.notify_only_grade`（当前 `["S"]`）里的等级、且不在 `dedupe_hours`（12h）去重窗口内才推。
- 推送入口是 `notify()` → `_bark_push()`；Actions 环境（`GITHUB_ACTIONS=true`）或设置了 `BARK_URL` 时走 Bark。
- 手动验证：Actions 页 → 挂刀采样 → Run workflow → 勾 `test_push` → 会发一条「挂刀监控测试」Bark。

## 本地手动跑（可选）

```bash
export SMIS_SIGN_KEY='...' SMIS_AUTH2='...'   # 或直接在自己电脑用原版脚本
python 挂刀监控.py --once
python build_site.py
```