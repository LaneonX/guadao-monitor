#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端挂刀助手 · 日检（selfcheck）

每天 21:30（北京时间）由 workflow `selfcheck.yml` 运行（Cloudflare 节拍器准点 dispatch，GitHub schedule 作备用）。
检查三件事是否正常，并把结果用真实 Bark 通道推一条日检消息（既报平安，也顺带验证推送链路）：

  1. 采样：今天该采的轮次数量够不够、最新快照是否跟得上、静默时段（23:00–08:00）有没有偷采；
  2. 节拍：最近 60 分钟 GitHub Actions 的 workflow_dispatch 是否按 ~5 分钟到达，今天有没有失败的运行；
  3. 推送：config 的提醒口径（notify=true、只推 S）、BARK_URL 是否就位，并实际调用 挂刀监控.notify() 发一条日检。

结果追加到 selfcheck.log 并写 selfcheck_status.json；任一项不过 → 退出码 1（workflow 标红）+ 推送标题带「异常」。
"""
import csv
import importlib.util
import json
import math
import os
import sys
import urllib.request
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CST = ZoneInfo("Asia/Shanghai")
LOG = os.path.join(HERE, "selfcheck.log")
STATUS = os.path.join(HERE, "selfcheck_status.json")
REPO = os.environ.get("GITHUB_REPOSITORY") or "LaneonX/guadao-monitor"
TOKEN = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()

sys.path.insert(0, HERE)
import gate  # noqa: E402


def say(msg):
    line = f"[{datetime.now(CST):%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def gh_get(path):
    url = "https://api.github.com" + path
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "guadao-selfcheck",
    })
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def parse_cst(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(CST)
    except Exception:
        return None


def load_sample_runs(since_utc):
    """取今天（北京时间）的『挂刀采样』workflow 运行记录，最多翻 4 页。"""
    runs, page = [], 1
    while page <= 4:
        j = gh_get(f"/repos/{REPO}/actions/workflows/sample.yml/runs?per_page=100&page={page}")
        batch = j.get("workflow_runs") or []
        stop = False
        for r in batch:
            c = parse_cst(r.get("created_at"))
            if c is None:
                continue
            if c < since_utc:
                stop = True
                break
            runs.append(r)
        if stop or len(batch) < 100:
            break
        page += 1
    return runs


def read_snapshots(d):
    path = os.path.join(HERE, "data", f"快照_{d:%Y-%m-%d}.csv")
    if not os.path.exists(path):
        return []
    stamps = {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                ts = (row.get("时间") or "").strip()
                if not ts:
                    continue
                try:
                    t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
                except Exception:
                    continue
                g = (row.get("等级") or "").strip().upper()
                d0 = stamps.setdefault(t, {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0, "n": 0})
                d0["n"] += 1
                if g in d0:
                    d0[g] += 1
    except Exception:
        return []
    return [(t, stamps[t]) for t in sorted(stamps)]


def main():
    now = datetime.now(CST)
    today = now.date()
    force = str(os.environ.get("FORCE") or "").strip().lower() in ("1", "true", "yes")

    # 同日幂等：Worker 准点触发成功后，GitHub 备用 schedule 可能晚几十分钟又跑一次；
    # 若今天已经「正常」自检过，直接跳过，避免重复发一条 Bark 报平安。
    # 若上次是「异常」或带 FORCE，则允许重跑（便于修复后立刻复检）。
    if not force and os.path.exists(STATUS):
        try:
            with open(STATUS, encoding="utf-8") as f:
                prev = json.load(f)
            if str(prev.get("checked_at", ""))[:10] == str(today) and prev.get("ok") is True:
                print(f"今日已自检正常（{prev.get('checked_at')}），本次跳过，不重复推送。", flush=True)
                return 0
        except Exception:
            pass

    checks = {}
    notes = []

    # ---------- 配置与推送口径 ----------
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8-sig") as f:
            cfg = json.load(f)
        grades = (cfg.get("rules") or {}).get("notify_only_grade") or []
        cfg_ok = bool(cfg["runtime"].get("notify", True)) and ("S" in [str(x).upper() for x in grades])
        bark_env = bool((os.environ.get("BARK_URL") or "").strip())
        checks["push_config"] = {"ok": bool(cfg_ok and bark_env),
                                 "notify": cfg["runtime"].get("notify"), "grades": grades,
                                 "bark_env": bark_env}
    except Exception as ex:
        checks["push_config"] = {"ok": False, "error": f"{type(ex).__name__}: {ex}"}

    # ---------- 采样 ----------
    lv, wname = gate.today_level(today)
    interval = gate.CADENCE[lv]
    snap = read_snapshots(today)
    rounds = len(snap)
    last_snap_t, last_cnt = (snap[-1] if snap else (None, None))
    last = gate.last_sample()
    ws = datetime.combine(today, dtime(8, 0), tzinfo=CST)
    we = datetime.combine(today, dtime(23, 0), tzinfo=CST)
    in_window = ws <= now < we
    try:
        if in_window:
            due = ws if (last is None or last < ws) else last + timedelta(minutes=interval - gate.GRACE_MIN)
            overdue = (now - due).total_seconds() / 60.0
            fresh_ok = overdue <= 20.0
            snap_match = bool(last_snap_t and last and abs((last_snap_t - last).total_seconds()) <= 20 * 60)
            elapsed = (now - ws).total_seconds() / 60.0
            expected = 1 + int(elapsed // interval)
            tol = max(2, math.ceil(expected * 0.05))
            count_ok = rounds >= expected - tol
            checks["sampling"] = {
                "ok": bool(fresh_ok and snap_match and count_ok),
                "level": lv, "window_name": wname, "interval_min": interval,
                "rounds_today": rounds, "expected_min": expected - tol,
                "last_sample": last.strftime("%H:%M:%S") if last else None,
                "due_at": due.strftime("%H:%M:%S"), "overdue_min": round(overdue, 1),
                "fresh_ok": fresh_ok, "snap_match": snap_match, "count_ok": count_ok,
                "last_snapshot": last_snap_t.strftime("%H:%M:%S") if last_snap_t else None,
                "last_counts": last_cnt,
            }
            if not fresh_ok:
                notes.append(f"采样滞后：{last.strftime('%H:%M') if last else '无记录'} 后已超点 {overdue:.0f} 分钟")
            if not snap_match:
                notes.append("最新快照时间与 .last_sample 对不上")
            if not count_ok:
                notes.append(f"今日只采 {rounds} 轮（应≥{expected - tol}）")
        else:
            checks["sampling"] = {"ok": True, "level": lv, "interval_min": interval,
                                  "rounds_today": rounds, "note": "当前不在采样窗[08:00,23:00)，只查静默"}
    except Exception as ex:
        checks["sampling"] = {"ok": False, "error": f"{type(ex).__name__}: {ex}"}
        notes.append("采样检查出错")

    # 静默时段有没有偷采（今天的快照里，00:00–08:00 或 23:00 之后）
    intrusions = [t.strftime("%H:%M:%S") for t, _ in snap if not (dtime(8, 0) <= t.time() < dtime(23, 0))]
    checks["silent"] = {"ok": len(intrusions) == 0, "intrusions": intrusions}
    if intrusions:
        notes.append("静默时段有采样：" + ", ".join(intrusions[:3]))

    # ---------- 节拍 / 运行 ----------
    try:
        if not TOKEN:
            raise RuntimeError("缺 GH_TOKEN（workflow 未给 actions: read 权限？）")
        day_start_utc = ws.astimezone(ZoneInfo("UTC"))
        runs = load_sample_runs(day_start_utc)
        disp = []
        failed = []
        for r in runs:
            c = parse_cst(r.get("created_at"))
            if c is None:
                continue
            if r.get("event") == "workflow_dispatch":
                disp.append(c)
            if r.get("conclusion") in ("failure", "timed_out"):
                failed.append((r.get("id"), c.strftime("%H:%M"), r.get("conclusion")))
        recent = sorted(t for t in disp if t >= now - timedelta(minutes=60))
        gaps = [(recent[i] - recent[i - 1]).total_seconds() / 60.0 for i in range(1, len(recent))]
        max_gap = max(gaps) if gaps else None
        # 期望 12 次/小时；自检本身由 21:30 那一跳叫醒，可能比采样 dispatch 晚几秒，允许少 3 次
        cadence_ok = len(recent) >= 9 and max_gap is not None and max_gap <= 15.0
        run_ok = len(failed) == 0
        checks["workflow"] = {
            "ok": bool(cadence_ok and run_ok),
            "dispatch_runs_today": len(disp), "failed_today": len(failed),
            "last60_dispatch": len(recent), "last60_max_gap_min": round(max_gap, 1) if max_gap is not None else None,
            "recent_gap_ok": cadence_ok, "failed_sample": failed[:3],
        }
        if not cadence_ok:
            notes.append(f"节拍异常：近60分钟 dispatch {len(recent)} 次，最大间隔 {max_gap if max_gap is None else round(max_gap, 1)} 分钟")
        if not run_ok:
            notes.append(f"今日有 {len(failed)} 次运行失败")
    except Exception as ex:
        checks["workflow"] = {"ok": False, "error": f"{type(ex).__name__}: {ex}"}
        notes.append("节拍检查出错")

    # ---------- 推送实测（用生产同一条 notify → Bark 路径） ----------
    ok_all_before_push = all(v.get("ok") for v in checks.values())
    head = f"挂刀云检日检｜{'正常' if ok_all_before_push else '异常'}"
    sl = checks.get("sampling", {})
    wf = checks.get("workflow", {})
    if sl.get("last_counts"):
        c = sl["last_counts"]
        snap_txt = f"{sl.get('last_snapshot', '-')[:5]}，{c['n']} 条（S{c['S']} A{c['A']} B{c['B']} C{c['C']} D{c['D']}）"
    else:
        snap_txt = "今日暂无快照"
    body_lines = [
        f"{today:%m-%d} {lv}档（{wname}）·每{interval}分钟",
        f"采样：今日{rounds}轮；最新 {snap_txt}",
        f"节拍：近60分 {wf.get('last60_dispatch', '-')} 次，最大间隔 {wf.get('last60_max_gap_min', '-')} 分；今日失败 {wf.get('failed_today', '-')} 次",
    ]
    if notes:
        body_lines.append("异常：" + "；".join(notes)[:160])
    else:
        body_lines.append("三路（采样·节拍·推送）正常，本条即推送实测")
    body = "\n".join(body_lines)

    push = {"ok": False, "detail": ""}
    try:
        spec = importlib.util.spec_from_file_location("guadao_core", os.path.join(HERE, "挂刀监控.py"))
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        push["ok"] = bool(core.notify(head, body))
        push["detail"] = "core.notify 已调用"
    except Exception as ex:
        push["detail"] = f"{type(ex).__name__}: {ex}"
        notes.append("推送实测抛异常")
    checks["push_live"] = push
    if not push["ok"]:
        notes.append("Bark 推送实测失败")

    ok = all(v.get("ok") for v in checks.values())
    title = f"挂刀云检日检｜{'正常' if ok else '异常'}"
    summary = f"{title}｜" + "；".join(body_lines[1:])
    status = {"checked_at": now.strftime("%Y-%m-%d %H:%M:%S"), "ok": ok, "checks": checks, "summary": summary}
    try:
        with open(STATUS, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    for line in body_lines:
        say(line)
    say(summary)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())