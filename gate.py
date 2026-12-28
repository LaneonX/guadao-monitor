#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采样节拍闸（GitHub Actions 用）：决定本轮 5 分钟 tick 要不要真的采样。

规则（用户 2026-12-08 定段位频率、2026-12-16 定静默时段）：
- 只在 08:00–23:00（北京时间）采样；23:00–次日 08:00 不采。
- 频率看「今天」落在事件日历 events_extra.json 的哪个时段窗：
  S / A → 每 5 分钟；B → 每 30 分钟；C / D → 每 60 分钟。
- 未落入任何时段窗时按 A 档（历史约定默认）。
- 上一次真正采样的时间记在 .last_sample，cron 延迟不会导致连采。

用法：
    python gate.py            # 判定；结果写 $GITHUB_OUTPUT 的 run=true/false 并打印原因
    python gate.py --mark [--at ISO]   # 采样成功后记录 .last_sample（默认现在；建议传 gate 判定的时刻）
    python gate.py --status   # 只打印今天段位与频率
"""
import json
import os
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CST = ZoneInfo("Asia/Shanghai")
MARK = os.path.join(HERE, ".last_sample")
START_H, END_H = 8, 23          # 采样窗 [08:00, 23:00)
CADENCE = {"S": 5, "A": 5, "B": 30, "C": 60, "D": 60}
GRACE_MIN = 1.0                 # 节拍对齐宽限（分钟）


GAME_LABELS = {"cs": "CS2", "dota2": "Dota2"}


def today_level(d=None):
    """返回 (采样节拍等级, 时段名称/分游戏评级)。
    分游戏评级时取「最急」的一档（5 < 30 < 60 分钟），因为一次抓取同时覆盖 CS2 与 Dota2；
    旧数据只有单一 level 时保持兼容。"""
    d = d or datetime.now(CST).date()
    try:
        with open(os.path.join(HERE, "events_extra.json"), encoding="utf-8-sig") as f:
            doc = json.load(f)
        wins = doc.get("windows") if isinstance(doc, dict) else None
        for w in (wins or []):
            try:
                s = date.fromisoformat(str(w.get("start"))[:10])
                e = date.fromisoformat(str(w.get("end"))[:10])
            except Exception:
                continue
            if s <= d <= e:
                name = str(w.get("name") or "")
                levels = w.get("levels")
                pairs = []
                if isinstance(levels, dict):
                    for k, v in levels.items():
                        lv = str(v or "").upper()
                        if lv in CADENCE:
                            pairs.append((str(k), lv))
                if pairs:
                    eff = min((lv for _k, lv in pairs), key=lambda x: CADENCE[x])
                    detail = " / ".join(
                        f"{GAME_LABELS.get(k, k)} {lv}" for k, lv in pairs
                    )
                    return eff, f"{name}｜{detail}"
                lv = str(w.get("level") or "").upper()
                if lv in CADENCE:
                    return lv, name
    except Exception as ex:
        print("读事件日历失败，按 A 档处理：", ex)
    return "A", "（未落入任何时段窗，默认按 A 档）"


def last_sample():
    try:
        with open(MARK, encoding="utf-8") as f:
            t = datetime.fromisoformat(f.read().strip())
        return t if t.tzinfo else t.replace(tzinfo=CST)
    except Exception:
        return None


def main():
    now = datetime.now(CST)

    if "--mark" in sys.argv:
        at = None
        for i, a in enumerate(sys.argv):
            if a == "--at" and i + 1 < len(sys.argv):
                at = sys.argv[i + 1]
            elif a.startswith("--at="):
                at = a.split("=", 1)[1]
        try:
            t = datetime.fromisoformat(at) if at else now
            if t.tzinfo is None:
                t = t.replace(tzinfo=CST)
        except Exception:
            t = now
        with open(MARK, "w", encoding="utf-8") as f:
            f.write(t.isoformat(timespec="seconds"))
        print(f"已记录本轮采样时间：{t:%Y-%m-%d %H:%M:%S}（起点）")
        return

    lv, name = today_level(now.date())
    interval = CADENCE[lv]

    if "--status" in sys.argv:
        print(f"今天 {now:%Y-%m-%d} 段位 {lv}（{name}）→ 每 {interval} 分钟一采；采样窗 08:00–23:00")
        return

    def emit(run, why):
        print(why)
        out = os.environ.get("GITHUB_OUTPUT")
        if out:
            with open(out, "a", encoding="utf-8") as f:
                f.write("run=%s\n" % ("true" if run else "false"))
                f.write("reason=%s\n" % why.replace("\n", " "))
                f.write("at=%s\n" % now.isoformat(timespec="seconds"))

    if not (START_H <= now.hour < END_H):
        emit(False, f"静默时段（23:00–次日08:00）：现在 {now:%H:%M}，不采样")
        return

    last = last_sample()
    if last is not None:
        elapsed = (now - last).total_seconds() / 60
        # 60 秒宽限：节拍器在整 5 分钟触发，而 .last_sample 记的是上一轮「开始时刻」（可能落在 xx:00:25），
        # 到 xx:05:00 时只过了 4 分 35 秒；宽限 1 分钟让下一个 5 分钟 tick 能接上，避免 S/A 档退化成 10 分钟一采。
        if elapsed < interval - GRACE_MIN:
            emit(False, f"今日 {lv} 档（{name}）每 {interval} 分钟一采；距上次 {elapsed:.1f} 分钟，本轮跳过")
            return
        emit(True, f"今日 {lv} 档（{name}）每 {interval} 分钟一采；距上次 {elapsed:.1f} 分钟 → 采样")
    else:
        emit(True, f"今日 {lv} 档（{name}）每 {interval} 分钟一采；无上次记录 → 采样")


if __name__ == "__main__":
    main()