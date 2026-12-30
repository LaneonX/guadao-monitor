#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云端挂刀助手 · 早间日检（selfcheck）

每天 08:15 / 08:45（北京时间）由 workflow 的 GitHub schedule 触发一次（同日只实际执行一次）。
旧的 Cloudflare 23:05–23:50 夜间 dispatch 会由 --guard 忽略；若将来重部署 Cloudflare 节拍器，也改到早上。
检查对象是「昨日」完整采样日（08:00–23:00），四路：
  1. 采样：昨日该采的轮次够不够、最后一轮是否及时、静默时段有没有偷采；
  2. 节拍：昨日 22:00–23:00 GitHub Actions 的 workflow_dispatch 是否按 ~5 分钟到达；
  3. 云主机：cloud-hb 分支心跳是否在 24 小时内（hd_sampling 每轮成功后上报）；
  4. 推送：config 推送口径、BARK_URL 是否就位，并实际发一条日检 Bark（既是报平安也是推送实测）。

发现异常时先做安全的自动修复尝试：
  - 采样异常：实测 smis 接口；接口正常且今日还没有新采样时，自动 dispatch sample.yml 补采一轮；
  - 推送实测失败：立即重试一次 Bark；
  - 签名算法升级、节拍器断跳、静默偷采、推送配置缺失等无法由脚本安全修复的 → 标红并 Bark 告警。

结果追加到 selfcheck.log 并写 selfcheck_status.json；所有异常已修复/已触发修复 → 退出码 0，仍有未解决项 → 退出码 1。
"""
import base64
import csv
import importlib.util
import json
import math
import os
import sys
import urllib.error
import urllib.request
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CST = ZoneInfo("Asia/Shanghai")
UTC = ZoneInfo("UTC")
LOG = os.path.join(HERE, "selfcheck.log")
STATUS = os.path.join(HERE, "selfcheck_status.json")
CLOUD_HB_BRANCH = "cloud-hb"
CLOUD_HB_PATH = "cloud_heartbeat.json"
CLOUD_HB_MAX_AGE_HOURS = 24.0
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


def load_status():
    try:
        with open(STATUS, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_output(path, run, reason):
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("run=%s\n" % ("true" if run else "false"))
            f.write("reason=%s\n" % reason.replace("\n", " "))
    except Exception:
        pass


def guard():
    """决定本次触发是否真的执行日检：
    - force=true：手动强制立即执行（忽略时间窗口与当日去重）；
    - GitHub schedule：早间定时触发（即使 GitHub 偶发延迟也执行）；
    - 其他 workflow_dispatch：仅限北京时间 08:00–11:59 且当天尚未检查过
      （这样旧 Cloudflare Worker 23:05 的夜间触发会被忽略，不会又把云检跑回深夜）。
    """
    now = datetime.now(CST)
    event = (os.environ.get("EVENT_NAME") or "").strip()
    force = str(os.environ.get("FORCE") or "").strip().lower() in ("1", "true", "yes")
    run, reason = True, ""
    if force:
        reason = "force=true（手动强制）"
    elif event == "schedule":
        reason = "GitHub schedule 早间定时"
    elif 8 <= now.hour < 12:
        reason = f"workflow_dispatch 早间窗口（{now:%H:%M}）"
    else:
        run = False
        reason = f"{event or 'dispatch'} 非早间窗口（现在 {now:%H:%M}），忽略夜间/非早间触发"

    if run and not force:
        st = load_status()
        today_s = now.strftime("%Y-%m-%d")
        if str(st.get("run_date") or "") == today_s:
            run = False
            reason = f"今日已检查过（run_date={today_s}），跳过重复触发"

    print(f"guard: run={'true' if run else 'false'}｜{reason}", flush=True)
    write_output(os.environ.get("GITHUB_OUTPUT"), run, reason)
    return 0


def gh_headers():
    return {
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "guadao-selfcheck",
    }


def gh_get(path):
    req = urllib.request.Request("https://api.github.com" + path, headers=gh_headers())
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def gh_post(path, payload):
    data = json.dumps(payload).encode("utf-8")
    headers = gh_headers()
    headers["Content-Type"] = "application/json"
    req = urllib.request.Request("https://api.github.com" + path, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


def parse_cst(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(CST)
    except Exception:
        return None


def check_cloud_heartbeat(now):
    """读 cloud-hb 分支上的云主机 hd_sampling 心跳；超过阈值未更新视为停更。"""
    if not TOKEN:
        return {"ok": False, "error": "缺 GH_TOKEN"}
    try:
        j = gh_get(f"/repos/{REPO}/contents/{CLOUD_HB_PATH}?ref={CLOUD_HB_BRANCH}")
        raw = base64.b64decode(j.get("content") or "")
        hb = json.loads(raw.decode("utf-8"))
        t = parse_cst(hb.get("updated_at"))
        if t is None:
            raise ValueError("updated_at 无法解析")
        age = (now - t).total_seconds() / 3600.0
        ok = -0.25 <= age <= CLOUD_HB_MAX_AGE_HOURS
        return {"ok": bool(ok), "last_seen": t.strftime("%Y-%m-%d %H:%M:%S"),
                "age_hours": round(age, 1), "max_age_hours": CLOUD_HB_MAX_AGE_HOURS,
                "host": hb.get("host")}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return {"ok": False, "last_seen": None, "error": "cloud-hb 分支或心跳文件不存在"}
        return {"ok": False, "last_seen": None, "error": f"HTTP {e.code}"}
    except Exception as ex:
        return {"ok": False, "last_seen": None, "error": f"{type(ex).__name__}: {ex}"}


def load_core():
    spec = importlib.util.spec_from_file_location("guadao_core", os.path.join(HERE, "挂刀监控.py"))
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    return core


def load_sample_runs(since_utc):
    """取目标日（北京时间）之后的『挂刀采样』workflow 运行记录，最多翻 4 页。"""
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


def probe_upstream(core):
    """实测 smis 接口是否可用（只读 1 页，不写快照、不记采样时间）。"""
    if not os.environ.get("SMIS_SIGN_KEY") or not os.environ.get("SMIS_AUTH2"):
        return False, "缺少 SMIS_SIGN_KEY / SMIS_AUTH2（Secrets 未注入）"
    try:
        cfg = core.load_config()
        j = core.api_post("/commodity/exchange", core.build_payload(cfg, 1))
        code = j.get("code")
        if code != 200:
            return False, f"接口返回异常 code={code} msg={j.get('message', '')}"
        rows = core.extract_page_rows(j)
        if not rows:
            return False, "接口 code=200 但分页为空（可能字段/结构变更）"
        return True, f"接口探测成功：code=200，首页 {len(rows)} 条"
    except Exception as ex:
        return False, f"{type(ex).__name__}: {ex}"


def current_sampling_ok(now, interval):
    """看今天是否已经有新鲜采样（用来决定要不要 dispatch 补采）。"""
    last = gate.last_sample()
    if last is None:
        return False, "无 .last_sample 记录"
    if last.date() != now.date():
        return False, f"最后采样还是 {last:%m-%d %H:%M}"
    age = (now - last).total_seconds() / 60.0
    if age < -2:
        return False, f".last_sample 晚于当前时间（{last:%H:%M}）"
    if age <= interval + 20:
        return True, f"今日 {last:%H:%M} 已恢复采样（{age:.0f} 分钟前）"
    return False, f"今日最后采样 {last:%H:%M}，已过去 {age:.0f} 分钟"


def dispatch_sample():
    """自动触发一轮 sample workflow；当前作业与 sample 共用并发锁，会在本作业结束后立即执行。"""
    if not TOKEN:
        return False, "缺 GH_TOKEN"
    try:
        status = gh_post(f"/repos/{REPO}/actions/workflows/sample.yml/dispatches", {"ref": "main"})
        if status == 204:
            return True, "已 dispatch sample.yml（HTTP 204）"
        return False, f"dispatch 返回 HTTP {status}"
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:120]
        return False, f"dispatch HTTP {e.code}: {body}"
    except Exception as ex:
        return False, f"dispatch {type(ex).__name__}: {ex}"


def collect_checks(now, day):
    """检查目标日（昨日或今日）的采样 / 静默 / 节拍 / 推送配置；返回 checks, snap, notes, 元数据。"""
    checks, notes = {}, []
    label = "昨日" if day < now.date() else "今日"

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
    d_ws = datetime.combine(day, dtime(8, 0), tzinfo=CST)
    d_we = datetime.combine(day, dtime(23, 0), tzinfo=CST)
    check_at = d_we + timedelta(minutes=5)  # 模拟目标日 23:05 收尾检查
    lv, wname = gate.today_level(day)
    interval = gate.CADENCE[lv]
    snap = read_snapshots(day)
    rounds = len(snap)
    last_snap_t, last_cnt = (snap[-1] if snap else (None, None))
    try:
        expected = 1 + int(((d_we - d_ws).total_seconds() / 60.0 - 1.0) // interval)
        tol = max(2, math.ceil(expected * 0.05))
        fresh_ok = False
        due = None
        overdue = None
        if last_snap_t is not None:
            due = last_snap_t + timedelta(minutes=interval - gate.GRACE_MIN)
            overdue = (check_at - due).total_seconds() / 60.0
            fresh_ok = overdue <= 20.0
        snap_match = bool(last_snap_t and last_snap_t.date() == day)
        count_ok = rounds >= expected - tol
        checks["sampling"] = {
            "ok": bool(fresh_ok and snap_match and count_ok),
            "target_date": str(day),
            "level": lv, "window_name": wname, "interval_min": interval,
            "rounds_day": rounds, "expected_min": expected - tol,
            "last_sample": last_snap_t.strftime("%H:%M:%S") if last_snap_t else None,
            "due_at": due.strftime("%H:%M:%S") if due else None,
            "overdue_min": round(overdue, 1) if overdue is not None else None,
            "fresh_ok": fresh_ok, "snap_match": snap_match, "count_ok": count_ok,
            "last_snapshot": last_snap_t.strftime("%H:%M:%S") if last_snap_t else None,
            "last_counts": last_cnt,
        }
        if last_snap_t is None:
            notes.append(f"{label}无快照（{day:%m-%d} 没有任何采样）")
        elif not fresh_ok:
            notes.append(f"采样滞后：最后一轮 {last_snap_t:%H:%M}，收尾检查超点 {overdue:.0f} 分钟")
        if not snap_match:
            notes.append(f"{label}最新快照日期对不上")
        if not count_ok:
            notes.append(f"{label}只采 {rounds} 轮（应≥{expected - tol}）")
    except Exception as ex:
        checks["sampling"] = {"ok": False, "error": f"{type(ex).__name__}: {ex}"}
        notes.append("采样检查出错")

    # ---------- 静默时段有没有偷采 ----------
    intrusions = [t.strftime("%H:%M:%S") for t, _ in snap if not (dtime(8, 0) <= t.time() < dtime(23, 0))]
    checks["silent"] = {"ok": len(intrusions) == 0, "target_date": str(day), "intrusions": intrusions}
    if intrusions:
        notes.append(f"{label}静默时段有采样：" + ", ".join(intrusions[:3]))

    # ---------- 节拍 / 运行 ----------
    try:
        if not TOKEN:
            raise RuntimeError("缺 GH_TOKEN（workflow 未给 actions: read 权限？）")
        runs = load_sample_runs(d_ws.astimezone(UTC))
        disp = []
        for r in runs:
            c = parse_cst(r.get("created_at"))
            if c is None or c.date() != day:
                continue
            if r.get("event") == "workflow_dispatch":
                disp.append(c)
        recent = sorted(t for t in disp if d_we - timedelta(minutes=60) <= t < d_we)
        gaps = [(recent[i] - recent[i - 1]).total_seconds() / 60.0 for i in range(1, len(recent))]
        max_gap = max(gaps) if gaps else None
        cadence_ok = len(recent) >= 9 and max_gap is not None and max_gap <= 15.0
        checks["workflow"] = {
            "ok": bool(cadence_ok),
            "target_date": str(day),
            "dispatch_runs_day": len(disp),
            "last60_dispatch": len(recent), "last60_max_gap_min": round(max_gap, 1) if max_gap is not None else None,
            "recent_gap_ok": cadence_ok,
        }
        if not cadence_ok:
            notes.append(f"节拍异常：{label}22:00–23:00 dispatch {len(recent)} 次，最大间隔 {max_gap if max_gap is None else round(max_gap, 1)} 分钟")
    except Exception as ex:
        checks["workflow"] = {"ok": False, "error": f"{type(ex).__name__}: {ex}"}
        notes.append("节拍检查出错")

    # ---------- 云主机 hd_sampling 心跳 ----------
    hb = check_cloud_heartbeat(now)
    checks["cloud_heartbeat"] = hb
    if not hb.get("ok"):
        if hb.get("last_seen"):
            notes.append(f"云主机 hd_sampling 停更：最后心跳 {hb['last_seen']}（{hb.get('age_hours')} 小时前，阈值 {CLOUD_HB_MAX_AGE_HOURS:.0f}h）")
        else:
            notes.append(f"云主机 hd_sampling 心跳异常：{hb.get('error') or '无记录'}")

    meta = {"label": label, "lv": lv, "wname": wname, "interval": interval,
            "rounds": rounds, "last_cnt": last_cnt, "last_snap_t": last_snap_t}
    return checks, snap, notes, meta


def attempt_repairs(failed, checks, now, core, interval):
    """对可恢复的失败做安全的自动修复尝试，返回 repairs 记录。"""
    rep = {"attempted": False, "ok": False, "resolved": [], "unresolved": list(failed),
           "actions": [], "details": {}}
    failed = list(failed)
    if not failed:
        return rep

    def resolve(name, detail):
        if name in rep["unresolved"]:
            rep["unresolved"].remove(name)
        if name not in rep["resolved"]:
            rep["resolved"].append(name)
        rep["details"][name] = detail

    if "sampling" in failed:
        rep["attempted"] = True
        ok_probe, pmsg = probe_upstream(core)
        if ok_probe:
            cur_ok, cmsg = current_sampling_ok(now, interval)
            if cur_ok:
                rep["actions"].append(f"接口探测成功；{cmsg}，无需补采")
                resolve("sampling", f"{pmsg}；{cmsg}")
            else:
                ok_disp, dmsg = dispatch_sample()
                rep["actions"].append(f"{pmsg}；{dmsg}")
                if ok_disp:
                    resolve("sampling", f"{pmsg}；{dmsg}")
                else:
                    rep["details"]["sampling"] = f"{pmsg}；{dmsg}"
        else:
            rep["actions"].append(f"接口探测失败：{pmsg}")
            rep["details"]["sampling"] = pmsg

    if "workflow" in failed:
        rep["details"]["workflow"] = (
            f"节拍器缺跳无法由仓库脚本直接修复：{checks.get('workflow', {}).get('error') or '需检查 Cloudflare Worker / Actions 队列'}"
        )
    if "cloud_heartbeat" in failed:
        rep["details"]["cloud_heartbeat"] = "云主机 hd_sampling 停更/心跳缺失：GitHub 侧无法直接拉起云主机，需检查云主机 cron（ensure_cron.sh）"
    if "push_config" in failed:
        rep["details"]["push_config"] = "推送配置/Secret 缺失，脚本不能自行修改 Secrets"
    if "silent" in failed:
        rep["details"]["silent"] = "静默时段偷采属于历史记录，不能事后抹掉，需排查触发源"

    rep["ok"] = bool(rep["attempted"] and not rep["unresolved"])
    return rep


def main():
    now = datetime.now(CST)
    today = now.date()
    # 早间云检固定检查「昨日」完整采样日（08:00–23:00）；即使 GitHub schedule 延迟或手动 force 也查昨日，
    # 避免下午/晚上跑时把尚未结束的今天误判成缺轮次。
    day = today - timedelta(days=1)
    label = "昨日"

    core = load_core()
    checks, snap, notes, meta = collect_checks(now, day)
    lv, wname, interval = meta["lv"], meta["wname"], meta["interval"]
    rounds, last_cnt, last_snap_t = meta["rounds"], meta["last_cnt"], meta["last_snap_t"]

    pre_failed = [k for k, v in checks.items() if not v.get("ok")]
    day_ok = not pre_failed
    rep = attempt_repairs(pre_failed, checks, now, core, interval) if pre_failed else {
        "attempted": False, "resolved": [], "unresolved": [], "actions": [], "details": {}
    }

    # 先按修复结果确定标题与正文；最后一通 Bark 既报结果，也是一次真实推送实测。
    pre_resolved_ok = not rep["unresolved"]
    if day_ok:
        title = "挂刀云检日检｜正常"
    elif pre_resolved_ok:
        title = f"挂刀云检日检｜{label}异常·已自动尝试修复"
    else:
        title = "挂刀云检日检｜异常"

    if last_cnt:
        c = last_cnt
        snap_txt = f"{meta['last_snap_t']:%H:%M}，{c['n']} 条（S{c['S']} A{c['A']} B{c['B']} C{c['C']} D{c['D']}）"
    else:
        snap_txt = f"{label}暂无快照"

    wf = checks.get("workflow", {})
    hb = checks.get("cloud_heartbeat", {})
    hb_txt = f"{hb.get('last_seen')}（{hb.get('age_hours')}小时前）" if hb.get("last_seen") else "无心跳"
    body_lines = [
        f"{day:%m-%d} {lv}档（{wname}）·每{interval}分钟",
        f"采样：{label}{rounds}轮；最新 {snap_txt}",
        f"节拍：{label}22:00–23:00 dispatch {wf.get('last60_dispatch', '-')} 次，最大间隔 {wf.get('last60_max_gap_min', '-')} 分",
        f"云主机心跳：{hb_txt}",
    ]
    if notes:
        body_lines.append("异常：" + "；".join(notes)[:180])
    else:
        body_lines.append("四路（采样·节拍·云主机心跳·推送）正常，本条即推送实测")
    if rep["actions"]:
        body_lines.append("自动修复：" + "；".join(rep["actions"])[:180])
    if rep["unresolved"]:
        body_lines.append("未解决：" + "、".join(rep["unresolved"]) + "（需人工处理）")
    elif rep["attempted"]:
        body_lines.append("已自动触发修复，下轮云检会复核")

    # ---------- 推送实测（生产同一条 notify → Bark 路径） ----------
    initial_push_ok = False
    push_detail = ""
    try:
        initial_push_ok = bool(core.notify(title, "\n".join(body_lines)))
        push_detail = "core.notify 已调用"
    except Exception as ex:
        push_detail = f"{type(ex).__name__}: {ex}"

    if initial_push_ok:
        checks["push_live"] = {"ok": True, "detail": push_detail}
    else:
        # 推送失败：自动重试一次
        rep["attempted"] = True
        rep["actions"].append("Bark 推送首次失败，自动重试一次")
        retry_ok = False
        retry_detail = ""
        try:
            retry_ok = bool(core.notify(title, "\n".join(body_lines)))
            retry_detail = "重试 core.notify 已调用"
        except Exception as ex:
            retry_detail = f"重试异常 {type(ex).__name__}: {ex}"
        checks["push_live"] = {"ok": bool(retry_ok),
                               "detail": f"首次失败；{retry_detail}" if retry_ok else f"首次失败；重试仍失败：{retry_detail}"}
        if retry_ok:
            if "push_live" not in rep["resolved"]:
                rep["resolved"].append("push_live")
            rep["details"]["push_live"] = "首次失败，自动重试成功"
            body_lines.append("自动修复：Bark 推送首次失败，自动重试成功")
        else:
            if "push_live" not in rep["unresolved"]:
                rep["unresolved"].append("push_live")
            rep["details"]["push_live"] = "首次与重试均失败"
            body_lines.append("未解决：push_live（Bark 首次与重试均失败）")
        rep["ok"] = bool(rep["attempted"] and not rep["unresolved"])

    final_ok = bool(pre_resolved_ok and checks["push_live"]["ok"])
    if not final_ok and title.endswith("｜正常"):
        title = "挂刀云检日检｜异常"

    summary = f"{title}｜" + "；".join(body_lines[1:])
    status = {
        "checked_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "run_date": today.isoformat(),
        "target_date": day.isoformat(),
        "day_ok": bool(day_ok and checks["push_live"]["ok"]),
        "ok": final_ok,
        "checks": checks,
        "repairs": rep,
        "summary": summary,
    }
    try:
        with open(STATUS, "w", encoding="utf-8") as f:
            json.dump(status, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
    for line in body_lines:
        say(line)
    if rep["actions"]:
        say("自动修复记录：" + "；".join(rep["actions"]))
    if rep["unresolved"]:
        say("未解决项：" + "、".join(rep["unresolved"]))
    say(summary)
    return 0 if final_ok else 1


if __name__ == "__main__":
    if "--guard" in sys.argv:
        sys.exit(guard())
    sys.exit(main())