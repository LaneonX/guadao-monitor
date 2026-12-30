#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""云主机 hd_sampling 心跳近实时监控（挂在挂刀采样 workflow 的每 5 分钟 tick 上）。

- 北京时间 08:50–22:59：心跳超过 60 分钟未更新 → Bark 告警（同一次停更只发一次）
- 不在采样时段：不新发告警；若之前告警过，恢复后补发“已恢复”
- 状态写入 cloud_watch_state.json；只在告警/恢复/首次初始化时改文件，避免每 tick 提交
"""
import base64
import importlib.util
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
CST = ZoneInfo("Asia/Shanghai")
REPO = os.environ.get("GITHUB_REPOSITORY") or "LaneonX/guadao-monitor"
TOKEN = (os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
BRANCH = "cloud-hb"
PATH = "cloud_heartbeat.json"
STATE = os.path.join(HERE, "cloud_watch_state.json")
MAX_AGE_MIN = 60.0
ALERT_START = dtime(8, 50)
ALERT_END = dtime(23, 0)


def write_output(changed):
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write("changed=%s\n" % ("true" if changed else "false"))
        except Exception:
            pass


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)


def parse_cst(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(CST)
    except Exception:
        return None


def get_heartbeat():
    if not TOKEN:
        return None, None, "缺 GH_TOKEN"
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{REPO}/contents/{PATH}?ref={BRANCH}",
            headers={"Authorization": "Bearer " + TOKEN,
                     "Accept": "application/vnd.github+json",
                     "User-Agent": "guadao-cloud-watch"},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            j = json.load(r)
        raw = base64.b64decode(j.get("content") or "")
        hb = json.loads(raw.decode("utf-8"))
        t = parse_cst(hb.get("updated_at"))
        if t is None:
            return hb, None, "updated_at 无法解析"
        return hb, t, ""
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, None, "cloud-hb 分支或心跳文件不存在"
        return None, None, f"HTTP {e.code}"
    except Exception as ex:
        return None, None, f"{type(ex).__name__}: {ex}"


def notify(title, body):
    try:
        spec = importlib.util.spec_from_file_location("guadao_core", os.path.join(HERE, "挂刀监控.py"))
        core = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(core)
        return bool(core.notify(title, body))
    except Exception as ex:
        print(f"notify failed: {type(ex).__name__}: {ex}", flush=True)
        return False


def main():
    now = datetime.now(CST)
    state = load_state()
    hb, hb_t, err = get_heartbeat()
    active = ALERT_START <= now.time() < ALERT_END
    changed = False

    try:
        if hb_t is not None:
            age_min = (now - hb_t).total_seconds() / 60.0
            hb_txt = hb_t.strftime("%Y-%m-%d %H:%M:%S")
            if age_min <= MAX_AGE_MIN:
                if state.get("alerted"):
                    notify("云主机 hd_sampling 已恢复",
                           f"最新心跳 {hb_txt}（{age_min:.0f} 分钟前），云主机采样恢复。")
                    state = {"alerted": False, "last_heartbeat": hb_txt,
                             "recovered_at": now.strftime("%Y-%m-%d %H:%M:%S")}
                    changed = True
                elif not state:
                    state = {"alerted": False, "last_heartbeat": hb_txt,
                             "checked_at": now.strftime("%Y-%m-%d %H:%M:%S")}
                    changed = True
            elif active and not state.get("alerted"):
                notify("云主机 hd_sampling 停更告警",
                       f"最新心跳 {hb_txt}，已 {age_min:.0f} 分钟未更新（阈值 {MAX_AGE_MIN:.0f} 分钟）。"
                       "云主机容器可能已停机；容器内 watchdog 无法自行启动外部容器，请查看云主机。")
                state = {"alerted": True, "last_heartbeat": hb_txt,
                         "alerted_at": now.strftime("%Y-%m-%d %H:%M:%S"), "age_min": round(age_min, 1)}
                changed = True
            print(f"[{now:%Y-%m-%d %H:%M:%S}] heartbeat={hb_txt} age={age_min:.0f}m active={active} "
                  f"alerted={state.get('alerted', False)} changed={changed}", flush=True)
        elif active and not state.get("alerted"):
            msg = err or "心跳文件缺失"
            notify("云主机 hd_sampling 心跳异常",
                   f"{msg}；云主机 hd_sampling 可能未运行，请查看云主机。")
            state = {"alerted": True, "last_heartbeat": None, "error": msg,
                     "alerted_at": now.strftime("%Y-%m-%d %H:%M:%S")}
            changed = True
            print(f"[{now:%Y-%m-%d %H:%M:%S}] heartbeat missing: {msg} active={active} alerted=True", flush=True)
        else:
            print(f"[{now:%Y-%m-%d %H:%M:%S}] heartbeat unavailable ({err}) active={active} alerted={state.get('alerted', False)}", flush=True)
    except Exception as ex:
        print(f"[{now:%Y-%m-%d %H:%M:%S}] cloud_watch 异常（不阻塞采样）：{type(ex).__name__}: {ex}", flush=True)

    if changed:
        try:
            save_state(state)
        except Exception as ex:
            print(f"写状态失败：{ex}", flush=True)
            changed = False
    write_output(changed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
