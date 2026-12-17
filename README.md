# 挂刀助手 · 云端采样版（GitHub Actions + Pages）

把「挂刀助手」的采样搬到 GitHub Actions：不需要自己的电脑或云主机一直开着，
按「静默时段 + 当日事件段位」跑 `挂刀监控.py --once`，数据写回本仓库 `data/`，静态看板发到 GitHub Pages。
命中 S 级新标的时通过 Bark 推到手机。

节拍由两部分组成：Cloudflare Worker `gh-ticker`（cron `*/5 * * * *`，北京时间 08:00–22:59）每 5 分钟调
GitHub `workflow_dispatch` 叫醒本 workflow；真正是否采样由 `gate.py` 决定。GitHub 自带的 schedule 只留作备用
（实测 2026-12-17 凌晨 43 个 5 分钟 tick 只跑了 5 个，约 12%，靠它保不住 5 分钟档）。

## 目录

| 路径 | 说明 |
| --- | --- |
| `挂刀监控.py` | 与本地桌面版同源的采样脚本（Actions 版：鉴权常量改从 Secrets 读，`notify()` 增加 Bark 通道） |
| `config.json` | 与本地 2026-12-06 口径一致；只改了 `runtime.snapshot_dir="data"`、`snapshot_interval_minutes=0` |
| `events_extra.json` | 事件日历（Steamworks 自动同步会写回） |
| `price_history.csv` | 自有价格轨迹（脚本同目录） |
| `data/` | 每日快照 / 近失 / 漏斗 / 成交跟踪 / 近失跟踪 / 自检（脚本 `snapshot_dir`） |
| `build_site.py` | 用 `data/` 最新一轮生成 `docs/index.html` 与 `docs/state.json` |
| `gate.py` | 采样节拍闸：按「静默时段 + 今日事件段位」决定这一 tick 要不要真的采样 |
| `docs/` | GitHub Pages 站点根目录（手机看板，只读，noindex） |
| `.github/workflows/sample.yml` | 采样任务：checkout → 节拍闸 → 采样 → 看板 → 记时间 → 提交回 main |

## 运行节奏（用户 2026-12-08 / 12-16 定）

- **静默时段**：北京时间 23:00–次日 08:00 不采样；采样窗 08:00–23:00。
- **频率按今日事件段位**（`events_extra.json` 的 `windows.level`）：S / A 段每 5 分钟；B 段每 30 分钟；C / D 段每 60 分钟；未入任何时段窗按 A 档。
- 主节拍：Cloudflare Worker `gh-ticker`（账号 de561afa… 下，cron `*/5 * * * *`，KV 里 `gh:beat` 记心跳）调 `workflow_dispatch`。
  旧的 `hd-web` Worker 的 cron 已于 2026-12-17 停用（它 12-07 起一直在按旧口径每小时采一轮、推飞书，属于重复采样）。
- 备用的 GitHub schedule `cron: "2-59/5 0-14 * * *"`（UTC）实测很稀疏，只当兜底；`concurrency` 串行 + checkout 后重读 `.last_sample`，不会并发写数据。
- `gate.py` 用 `.last_sample` 判断是否到点：**记的是每轮开始时刻**（`--mark --at`），并带 1 分钟宽限，保证整 5 分钟 tick 能接上（否则 S/A 档会退化成 10 分钟一采）。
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