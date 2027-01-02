# -*- coding: utf-8 -*-
"""
Steam 挂刀监控（数据源 smis.club）
- 按 config.json 的筛选条件调站内接口取数
- 用 1/3/7/15/30 日涨跌做趋势排雷 + 打分
- 命中 A 级时弹 Windows 通知，并写 alerts.csv
用法：
    python 挂刀监控.py --once     只跑一次，打印当前全部候选
    python 挂刀监控.py --loop     持续轮询（间隔见 config.json）
    python 挂刀监控.py --test     发一条测试通知
"""
import base64, csv, hashlib, json, os, re, shutil, subprocess, sys, time
import urllib.request, urllib.error, urllib.parse
from datetime import date, datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(HERE, "config.json")
STATE_PATH = os.path.join(HERE, "state.json")
ALERT_CSV = os.path.join(HERE, "alerts.csv")
LOG_PATH = os.path.join(HERE, "monitor.log")

API_BASE = "https://smis.club/api"
# 2026-12-16 GitHub Actions 版：站点鉴权常量不再写进公开仓库，改从 Secrets 注入
SIGN_KEY = os.environ.get("SMIS_SIGN_KEY", "").encode("utf-8")
AUTH2 = os.environ.get("SMIS_AUTH2", "")
SERVER_OFFSET_MS = 0
APPID = {"cs2": "730", "dota2": "570"}
# S = 值得下手（A 里的优等生）；A = 可以看；B = 只记录；C = 分数不够；D = 踩了风险闸
GRADE_ORDER = {"S": 0, "A": 1, "B": 2, "C": 3, "D": 4}

# ---------------- AES-128-CBC（站点鉴权签名） ----------------
SBOX = [
0x63,0x7c,0x77,0x7b,0xf2,0x6b,0x6f,0xc5,0x30,0x01,0x67,0x2b,0xfe,0xd7,0xab,0x76,
0xca,0x82,0xc9,0x7d,0xfa,0x59,0x47,0xf0,0xad,0xd4,0xa2,0xaf,0x9c,0xa4,0x72,0xc0,
0xb7,0xfd,0x93,0x26,0x36,0x3f,0xf7,0xcc,0x34,0xa5,0xe5,0xf1,0x71,0xd8,0x31,0x15,
0x04,0xc7,0x23,0xc3,0x18,0x96,0x05,0x9a,0x07,0x12,0x80,0xe2,0xeb,0x27,0xb2,0x75,
0x09,0x83,0x2c,0x1a,0x1b,0x6e,0x5a,0xa0,0x52,0x3b,0xd6,0xb3,0x29,0xe3,0x2f,0x84,
0x53,0xd1,0x00,0xed,0x20,0xfc,0xb1,0x5b,0x6a,0xcb,0xbe,0x39,0x4a,0x4c,0x58,0xcf,
0xd0,0xef,0xaa,0xfb,0x43,0x4d,0x33,0x85,0x45,0xf9,0x02,0x7f,0x50,0x3c,0x9f,0xa8,
0x51,0xa3,0x40,0x8f,0x92,0x9d,0x38,0xf5,0xbc,0xb6,0xda,0x21,0x10,0xff,0xf3,0xd2,
0xcd,0x0c,0x13,0xec,0x5f,0x97,0x44,0x17,0xc4,0xa7,0x7e,0x3d,0x64,0x5d,0x19,0x73,
0x60,0x81,0x4f,0xdc,0x22,0x2a,0x90,0x88,0x46,0xee,0xb8,0x14,0xde,0x5e,0x0b,0xdb,
0xe0,0x32,0x3a,0x0a,0x49,0x06,0x24,0x5c,0xc2,0xd3,0xac,0x62,0x91,0x95,0xe4,0x79,
0xe7,0xc8,0x37,0x6d,0x8d,0xd5,0x4e,0xa9,0x6c,0x56,0xf4,0xea,0x65,0x7a,0xae,0x08,
0xba,0x78,0x25,0x2e,0x1c,0xa6,0xb4,0xc6,0xe8,0xdd,0x74,0x1f,0x4b,0xbd,0x8b,0x8a,
0x70,0x3e,0xb5,0x66,0x48,0x03,0xf6,0x0e,0x61,0x35,0x57,0xb9,0x86,0xc1,0x1d,0x9e,
0xe1,0xf8,0x98,0x11,0x69,0xd9,0x8e,0x94,0x9b,0x1e,0x87,0xe9,0xce,0x55,0x28,0xdf,
0x8c,0xa1,0x89,0x0d,0xbf,0xe6,0x42,0x68,0x41,0x99,0x2d,0x0f,0xb0,0x54,0xbb,0x16]
RCON = [0x01,0x02,0x04,0x08,0x10,0x20,0x40,0x80,0x1b,0x36]

def _xt(a):
    return ((a << 1) ^ 0x1b) & 0xff if a & 0x80 else (a << 1) & 0xff

def _mul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xt(a)
        b >>= 1
    return r

def _expand(key):
    w = [list(key[i*4:i*4+4]) for i in range(4)]
    for i in range(4, 44):
        t = w[i-1][:]
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= RCON[i//4-1]
        w.append([w[i-4][j] ^ t[j] for j in range(4)])
    return w

def _enc_block(block, w):
    s = [[block[c*4+r] for c in range(4)] for r in range(4)]
    for i in range(4):
        for r in range(4):
            s[r][i] ^= w[i][r]
    for rnd in range(1, 10):
        for r in range(4):
            for c in range(4):
                s[r][c] = SBOX[s[r][c]]
        for r in range(1, 4):
            s[r] = s[r][r:] + s[r][:r]
        for c in range(4):
            a = [s[0][c], s[1][c], s[2][c], s[3][c]]
            s[0][c] = _mul(a[0],2) ^ _mul(a[1],3) ^ a[2] ^ a[3]
            s[1][c] = a[0] ^ _mul(a[1],2) ^ _mul(a[2],3) ^ a[3]
            s[2][c] = a[0] ^ a[1] ^ _mul(a[2],2) ^ _mul(a[3],3)
            s[3][c] = _mul(a[0],3) ^ a[1] ^ a[2] ^ _mul(a[3],2)
        for i in range(4):
            for r in range(4):
                s[r][i] ^= w[rnd*4+i][r]
    for r in range(4):
        for c in range(4):
            s[r][c] = SBOX[s[r][c]]
    for r in range(1, 4):
        s[r] = s[r][r:] + s[r][:r]
    for i in range(4):
        for r in range(4):
            s[r][i] ^= w[40+i][r]
    return bytes(s[r][c] for c in range(4) for r in range(4))

def _cbc(pt, key, iv):
    w = _expand(key)
    pad = 16 - len(pt) % 16
    pt = pt + bytes([pad]) * pad
    out, prev = b"", iv
    for i in range(0, len(pt), 16):
        blk = bytes(x ^ y for x, y in zip(pt[i:i+16], prev))
        prev = _enc_block(blk, w)
        out += prev
    return out

class UpstreamError(RuntimeError):
    """上游数据接口异常（超时/522/返回 code!=200）。属于可重试的临时故障，不算采样成功。"""


def gh_output(key, value):
    """把结果写给 GitHub Actions 后续步骤（本地运行时没有 GITHUB_OUTPUT，直接忽略）。"""
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{key}={value}\n")
        except Exception:
            pass


def auth_token(msg):
    """站点 v2 签名：AES-CBC( v2|毫秒时间戳|4字节随机hex|SHA256(方法\n路径\n查询串\n请求体)前16位 )。"""
    return base64.b64encode(_cbc(msg.encode("utf-8"), SIGN_KEY, SIGN_KEY)).decode("utf-8")

def auth_headers(method, path, query="", body=""):
    ts = str(int(time.time() * 1000 + SERVER_OFFSET_MS))
    nonce = os.urandom(4).hex()
    raw = f"{method.upper()}\n{path}\n{query}\n{body}"
    sig = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return {"Auth": auth_token(f"v2|{ts}|{nonce}|{sig}"), "Auth2": AUTH2}

def _set_server_time(ms):
    global SERVER_OFFSET_MS
    SERVER_OFFSET_MS = int(ms) - int(time.time() * 1000)

def _sync_server_date(date_header):
    try:
        from email.utils import parsedate_to_datetime
        if date_header:
            dt = parsedate_to_datetime(date_header)
            if dt is not None:
                _set_server_time(dt.timestamp() * 1000)
    except Exception:
        pass

# ---------------- 日志 ----------------
def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

# ---------------- 配置 ----------------
DEFAULT_CONFIG = {
    "filter": {
        "platforms": ["buff", "uuyp", "c5", "eco"],
        "games": ["cs2", "dota2"],
        "min_price": 2,
        "max_price": 100,
        "min_steam_volume": 100,
        "week_change_min": -5,
        "week_change_max": 5,
        "ratio_min": 0.60,
        "ratio_max": 0.76,
        "max_spread_pct": 30,
        "fresh_minutes": 60
    },
    "rules": {
        "alert_ratio_max": 0.75,
        "min_score": 65,
        "b_score": 50,
        "risk_p30": 20,
        "risk_p30_low": -25,
        "risk_p15": -18,
        "risk_pos_max": 85,
        "s_score": 75,
        "s_ratio_max": 0.72,
        "s_spread_max": 16,
        "s_abs_spread_max": 1.5,
        "s_inv_days_fast": 7,
        "s_p3_max": 6,
        "risk_cushion": 0.45,
        "risk_p1_jump": 3,
        "risk_p1_gap": 4,
        "risk_p3_hot": 10,
        "risk_p1_fall": -2,
        "risk_p1_exclude": 15,
        "min_price_alert": 0,
        "dedupe_hours": 12,
        "notify_only_grade": ["S", "A"],
        "exit_ratio_cap": 0.80,
        "quote_offset_pct": 1.0,
        "exit_days_default": 8,
        "exit_days": {"sticker": 7, "case": 8}
    },
    "runtime": {
        "interval_seconds": 240,
        "notify": True,
        "max_pages": 3,
        "day1_abs_max": 4.0,
        "day1_soft_max": 2.0,
        "snapshot_enabled": True,
        "snapshot_interval_minutes": 60,
        "snapshot_dir": ""
    },
    "event_guard": {
        "enabled": True,
        "lead_days": 14,
        "tail_days": 7,
        "hint_days": 30,
        "auto_sync": True,
        "downgrade": False
    },
    "events": [
        {"name": "Steam 冬季特卖", "start": "2026-12-18", "end": "2027-01-05",
         "lead": 14, "tail": 7, "buy_risk": True,
         "affects": ["sticker", "case", "capsule", "souvenir", "skin", "immortal", "dota2"],
         "note": "第三方回补潮推高平台价、Steam 侧同步走弱，7 天冷却易整体落在促内"},
        {"name": "PGL 新加坡 Major", "start": "2026-11-24", "end": "2026-12-13",
         "lead": 7, "tail": 3, "buy_risk": False, "sell_window": True,
         "affects": ["case", "sticker"],
         "note": "赛事托举箱子与印花需求、Steam 价偏高，买入性价比下降、卖出相对有利"},
        {"name": "Steam 春季特卖", "start": "2027-03-19", "end": "2027-03-26",
         "lead": 14, "tail": 7, "buy_risk": True,
         "affects": ["sticker", "case", "capsule", "souvenir", "skin", "immortal", "dota2"],
         "note": "大促窗口，同冬促逻辑"},
        {"name": "Steam 夏季特卖", "start": "2027-06-25", "end": "2027-07-09",
         "lead": 14, "tail": 7, "buy_risk": True,
         "affects": ["sticker", "case", "capsule", "souvenir", "skin", "immortal", "dota2"],
         "note": "大促窗口，同冬促逻辑"}
    ],
    # 2026-12-07：时段窗（买入端口径）与"待观察"由 events_extra.json 提供，只做展示，不参与评级
    "windows": [],
    "watch": [],
    "category": {
        "enabled": False,
        "rules": {
            "sticker":  {"max_inv_days": 10, "max_spread_pct": 8,  "max_grade": "A"},
            "case":     {"max_inv_days": 30, "max_spread_pct": 12, "max_grade": "S"},
            "capsule":  {"max_inv_days": 20, "max_spread_pct": 10, "max_grade": "A"},
            "souvenir": {"max_inv_days": 20, "max_spread_pct": 10, "max_grade": "A"},
            "skin":     {"max_inv_days": 15, "max_spread_pct": 10, "max_grade": "A"},
            "immortal": {"max_inv_days": 20, "max_spread_pct": 12, "max_grade": "A"},
            "dota2":    {"max_inv_days": 20, "max_spread_pct": 16, "max_grade": "S"}
        }
    },
    "liquidity": {"warn_inv_days": 30, "deny_inv_days": 90, "warn_spread_pct": 8},
    # 价差分档：按平台价给不同的买卖价差上限（%），低价放宽、高价收紧。
    # 为空时退回 filter.max_spread_pct 的单值口径。
    "spread_tiers": [
        {"max_price": 10, "spread": 30},
        {"max_price": 30, "spread": 22},
        {"max_price": None, "spread": 15}
    ],
    "near_miss": {
        "enabled": True,
        "max_rows": 60,
        "score_floor": 45,
        # 2026-12-06：被入口拦下的样本补 +7 天前瞻标签（只记录、不提醒、不加频）
        "track_enabled": True,
        "track_days": 7,
        "track_max_per_day": 20,
        "track_slots": [[9, 13, 10], [18, 23, 10]],
        "track_recheck_max": 30,
        # 2026-12-06：每批给“原始流水里高频出现”的标的留名额，避免只按评分选、
        # 把反复被拦的低分标的永久挡在 7 天标签之外。
        "track_freq_slots": 3,
        "track_freq_lookback_days": 14,
        "track_freq_min_count": 2,
        "probes": [
            {"tag": "比例带", "ratio_min": 0.70, "ratio_max": 0.86, "max_pages": 3},
            {"tag": "量带", "ratio_min": 0.60, "ratio_max": 0.76,
             "min_steam_volume": 50, "week_change_min": -10, "week_change_max": 10,
             "max_pages": 2}
        ]
    },
    "track": {
        "enabled": True,
        "days": 7,
        "grades": ["S", "A"]
    },
    # 冷却期回溯：S/A 标的回看 cs 交易保护（7 天）之前的平台买入价，算“真实几折”
    "backcheck": {
        "enabled": True,
        "days": 7,
        "grades": ["S", "A", "B"],
        "platforms": ["buff", "c5", "eco", "uuyp"]
    },
    "selfcheck": {
        "on_boot": True,
        "notify_gap_hours": 6
    },
    "_说明": "filter 对应站点筛选；rules 是提醒规则；runtime 是轮询；events 是事件日历；category 是品类上限；liquidity 是流动性闸；near_miss 是入口外采样（只记录、不提醒）；selfcheck 是启动自检（几乎不打扰）。"
}

def load_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)
        return DEFAULT_CONFIG
    raw = None
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            with open(CONFIG_PATH, "r", encoding=enc) as f:
                raw = f.read()
            break
        except (UnicodeDecodeError, LookupError):
            continue
    if raw is None:
        raise RuntimeError("config.json 读不出来，请另存为 UTF-8")
    cfg = json.loads(raw)
    merged = json.loads(json.dumps(DEFAULT_CONFIG, ensure_ascii=False))
    for section in ("filter", "rules", "runtime", "event_guard", "liquidity",
                    "near_miss", "track", "backcheck", "selfcheck"):
        merged[section].update(cfg.get(section, {}))
    if isinstance(cfg.get("events"), list) and cfg["events"]:
        merged["events"] = cfg["events"][:]
    # 事件日历可外挂到 events_extra.json，改日历不用动 config.json
    # 2026-12-07 起支持两种结构：
    #   1) 新版 dict：{"updated": "...", "windows": [...], "events": [...], "watch": [...]}
    #   2) 旧版 list：元素 kind=window 的算时段窗，其余算事件本体
    # 时段窗只做展示与提示，不改评级、不降档（评级只看标的本身）。
    extra = os.path.join(HERE, "events_extra.json")
    if os.path.exists(extra):
        try:
            with open(extra, "r", encoding="utf-8-sig") as f:
                items = json.load(f)
            wins, evs, watch, upd = [], [], [], ""
            if isinstance(items, dict):
                wins = [x for x in (items.get("windows") or []) if isinstance(x, dict)]
                evs = [x for x in (items.get("events") or []) if isinstance(x, dict)]
                watch = [str(x) for x in (items.get("watch") or []) if x]
                upd = str(items.get("updated") or "")
            elif isinstance(items, list):
                wins = [x for x in items if isinstance(x, dict) and x.get("kind") == "window"]
                evs = [x for x in items if isinstance(x, dict) and x.get("kind") != "window"]
            if evs:
                # 外挂日历是权威版本：整表替换，避免 config.json 旧条目（如“夏季/夏日”）重复
                merged["events"] = evs
            if wins:
                merged["windows"] = sorted(wins, key=lambda x: str(x.get("start", "")))
            merged["watch"] = watch
            merged["calendar_updated"] = upd
        except Exception as ex:
            log(f"events_extra.json 读取失败：{ex}")
    if isinstance(cfg.get("category"), dict):
        if "enabled" in cfg["category"]:
            merged["category"]["enabled"] = bool(cfg["category"]["enabled"])
        if cfg["category"].get("rules"):
            merged["category"]["rules"].update(cfg["category"]["rules"])
    return merged

# ---------------- 接口 ----------------
def api_post(path, payload, timeout=25):
    body_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    body = body_text.encode("utf-8")
    last = None
    clock_retried = False
    for _ in range(3):
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://smis.club",
            "Referer": "https://smis.club/exchange",
            "Auth": auth_headers("POST", path, "", body_text)["Auth"],
            "Auth2": AUTH2,
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
        }
        try:
            req = urllib.request.Request(API_BASE + path, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                _sync_server_date(r.headers.get("Date"))
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 401:
                raw = e.read().decode("utf-8", "replace")
                try:
                    j = json.loads(raw)
                except Exception:
                    j = {}
                if j.get("code") == 40101 and not clock_retried:
                    st = (j.get("data") or {}).get("serverTime")
                    if st:
                        _set_server_time(st)
                    clock_retried = True
                    continue
                if j.get("code") == 40102:
                    raise UpstreamError(f"接口签名版本已过期（40102）：{j.get('message', '')}") from e
                raise UpstreamError(f"接口鉴权失败（{e.code}）：{j.get('message', raw[:120])}") from e
            time.sleep(1.5)
        except Exception as e:
            last = e
            time.sleep(1.5)
    raise UpstreamError(f"{type(last).__name__}: {last}") from last

def kline_position(cid, platform="steam", days=60, timeout=20):
    """算当前价在近 days 日（最低~最高）区间的百分位。
    返回 (位置%, 区间下沿, 区间上沿)；取不到就返回 (None, None, None)。
    用途：判断这笔是不是买在阶段顶部——30 日涨跌看不出“慢慢涨了两个月”的高位。
    默认 60 日：90 日会把更早的高点算进来，把当前位置稀释掉。"""
    query = "id=%s&platform=%s" % (cid, platform)
    h = auth_headers("GET", "/commodity/history/kline", query, "")
    headers = {
        "Accept": "application/json",
        "Origin": "https://smis.club",
        "Referer": "https://smis.club/commodity/%s" % cid,
        "Auth": h["Auth"],
        "Auth2": AUTH2,
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    }
    try:
        req = urllib.request.Request(
            "%s/commodity/history/kline?%s" % (API_BASE, query),
            headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            _sync_server_date(r.headers.get("Date"))
            d = json.loads(r.read().decode("utf-8")).get("data") or []
        if len(d) < 5 or not d[0] or not d[4]:
            return None, None, None
        close = d[4]
        i = len(close) - 1
        seg = close[max(0, i - days + 1):i + 1]
        if len(seg) < 30:          # 上市不足 30 天，位置没参考意义，跳过不误杀
            return None, None, None
        lo, hi = min(seg), max(seg)
        if hi <= lo:
            return 0.0, lo, hi
        return (close[i] - lo) / (hi - lo) * 100, lo, hi
    except Exception as ex:
        log("日线取不到：id=%s %s %s" % (cid, type(ex).__name__, ex))
        return None, None, None


def spread_cap(cfg, price):
    """按平台价取买卖价差上限（%）：低价放宽、高价收紧；无分档时回落 max_spread_pct"""
    f = (cfg or {}).get("filter") or {}
    base = float(f.get("max_spread_pct", 20) or 20)
    tiers = (cfg or {}).get("spread_tiers") or []
    try:
        p = float(price or 0)
    except Exception:
        p = 0.0
    for t in tiers:
        lim = t.get("max_price")
        if lim is None:
            return float(t.get("spread", base))
        if p and p <= float(lim):
            return float(t.get("spread", base))
    return base


def spread_site_cap(cfg):
    """站点查询取最宽一档，避免分档内允许的宽价差行被服务端先过滤掉"""
    f = (cfg or {}).get("filter") or {}
    base = float(f.get("max_spread_pct", 20) or 20)
    caps = [float(t.get("spread", base)) for t in ((cfg or {}).get("spread_tiers") or [])]
    return max(caps + [base])


def build_payload(cfg, page=1):
    f = cfg["filter"]
    games = f.get("games") or ["cs2", "dota2"]
    appid = APPID[games[0]] if len(games) == 1 else None
    return {
        "targetSelect": "0", "sellSelect": "0", "model": 0,
        "platforms": f["platforms"], "appid": appid,
        "minPrice": f["min_price"], "maxPrice": f["max_price"],
        "minTransactionQuantity": f["min_steam_volume"],
        "minWeekGrowthRate": f["week_change_min"] / 100,
        "maxWeekGrowthRate": f["week_change_max"] / 100,
        "minRate": f["ratio_min"], "maxRate": f["ratio_max"],
        "minSteamSellSubBuyRatio": spread_site_cap(cfg) / 100,
        "timeAfter": (datetime.now() - timedelta(minutes=f["fresh_minutes"]))
                     .strftime("%Y-%m-%d %H:%M:%S"),
        "pageNum": page, "pageSize": 50,
        "buffTax": 0.015, "buffLimit": 9999999,
        "uuypTax": 0.01, "uuypLimit": 9999999,
        "c5Tax": 0.01, "c5Limit": 100,
        "igxeTax": 0.006, "igxeLimit": 9999999,
        "ecoTax": 0, "ecoLimit": 9999999,
    }

def extract_page_rows(j):
    """取接口分页行：兼容旧版 data=[...] 与新版 data={"items":[...],"total":...}。
    结构不符合预期时抛 UpstreamError（由 main 按上游异常优雅跳过，不标红）。"""
    d = j.get("data")
    if isinstance(d, dict):
        d = d.get("items")
    if not isinstance(d, list):
        raise UpstreamError(f"接口 data 结构异常：{type(d).__name__}")
    if any(not isinstance(x, dict) for x in d):
        raise UpstreamError("接口 data 列表含非对象条目")
    return d

def fetch_all(cfg):
    rows = []
    for p in range(1, cfg["runtime"]["max_pages"] + 1):
        j = api_post("/commodity/exchange", build_payload(cfg, p))
        if j.get("code") != 200:
            msg = f"接口返回异常 code={j.get('code')} msg={j.get('message')}"
            log(msg)
            raise UpstreamError(msg)
        page_rows = extract_page_rows(j)
        rows.extend(page_rows)
        if len(page_rows) < 50:
            break
    return rows

# ---------------- 评分 ----------------
def clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))

def ratio_of(row):
    return row.get(f"{row['platform']}ToSteamBySellRatio") or 0.0

CATEGORY_CN = {"sticker": "印花", "case": "武器箱", "capsule": "胶囊",
               "souvenir": "纪念包", "music": "音乐盒", "skin": "枪皮/其他",
               "immortal": "Dota 不朽", "dota2": "Dota 其他"}
SELL_NET_RATE = 0.86956   # 挂价 → 实得，与界面/复盘表同口径（13.04% 费率）

def classify(row):
    """按名称与游戏粗分品类，用于品类上限与事件敏感度"""
    name = row.get("cnName") or ""
    game = (row.get("game") or "").strip().lower()
    if game in ("dota2", "dota 2", "570"):
        return "immortal" if ("不朽" in name or "至宝" in name) else "dota2"
    if "印花" in name:
        return "sticker"
    if "音乐盒" in name or "music kit" in name.lower():
        return "music"
    if "武器箱" in name or name.endswith("箱"):
        return "case"
    if "胶囊" in name:
        return "capsule"
    if "纪念" in name:
        return "souvenir"
    return "skin"

def event_flags(cfg, category, today=None):
    """返回 (是否落在买入风险窗, 事件提示文本)"""
    g = cfg.get("event_guard") or {}
    if not g.get("enabled", True):
        return False, ""
    today = today or date.today()
    hint_days = int(g.get("hint_days", 30))
    # 音乐盒单独标记后，事件匹配仍沿用原 skin 归类，避免静默躲开 Steam 大促降档；
    # 显示文案仍用 music，两者不冲突。
    match_cat = "skin" if category == "music" else category
    risk, hits = False, []
    for ev in cfg.get("events") or []:
        try:
            s = date.fromisoformat(str(ev["start"]))
            e = date.fromisoformat(str(ev["end"]))
        except Exception:
            continue
        lead = int(ev.get("lead", g.get("lead_days", 14)))
        tail = int(ev.get("tail", g.get("tail_days", 7)))
        if match_cat not in (ev.get("affects") or []):
            continue
        if s - timedelta(days=lead) <= today <= e + timedelta(days=tail):
            if today < s:
                phase = f"还有 {(s - today).days} 天开幕"
            elif today <= e:
                phase = f"进行中第 {(today - s).days + 1} 天"
            else:
                phase = f"已结束 {(today - e).days} 天"
            hits.append(f"{ev['name']} {phase}")
            if ev.get("sell_window") and today <= e:
                hits.append(f"出货窗口：{CATEGORY_CN.get(category, category)}需求抬升，"
                            f"适合按限价挂单出手（非涨价保证）")
            if ev.get("buy_risk"):
                risk = True
        elif today < s and (s - today).days <= hint_days:
            hits.append(f"{ev['name']} 还有 {(s - today).days} 天开幕（前瞻，不降档）")
    if not hits:
        return False, ""
    return risk, "；".join(hits)

# —— 时段窗（买入端口径，2026-12-07 新增）——
# 只用于「事件日历」页展示与一句提示，不参与评级、不降档。
WINDOW_LEVELS = {
    "S": ("相当推荐", "促后/淡季，可正常或加仓", "#0F7B3F"),
    "A": ("可做", "常态窗口，正常仓位", "#2563EB"),
    "B": ("谨慎", "信号混杂，减半仓、只挑 S 级", "#B45309"),
    "C": ("建议封仓", "大促前缘/事件冲击，别开新仓", "#C2410C"),
    "D": ("禁忌", "抛压峰值，严禁买入", "#B91C1C"),
}
WINDOW_GAME_LABELS = {"cs": "CS2", "dota2": "Dota2"}
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

def _parse_ymd(v):
    try:
        return date.fromisoformat(str(v))
    except Exception:
        return None

def window_levels(w):
    """时段窗按游戏拆分等级：返回 [(key, 显示名, 等级)]。
    优先读取 windows[].levels（cs/dota2 各自评级）；旧数据无 levels 时回退到 level。"""
    if not isinstance(w, dict):
        return []
    levels = w.get("levels")
    if isinstance(levels, dict) and levels:
        order = [k for k in ("cs", "dota2") if k in levels]
        order += [k for k in levels if k not in order]
        out = []
        for k in order:
            lv = str(levels.get(k) or "").upper()
            if lv:
                out.append((k, WINDOW_GAME_LABELS.get(k, str(k)), lv))
        return out
    lv = str(w.get("level") or "").upper()
    return [("all", "通用", lv)] if lv else []

def window_at(cfg, today=None):
    """返回今天所处的买入时段窗（dict），没有就 None"""
    today = today or date.today()
    for w in cfg.get("windows") or []:
        s, e = _parse_ymd(w.get("start")), _parse_ymd(w.get("end"))
        if s and e and s <= today <= e:
            return w
    return None

def window_brief(cfg, today=None):
    """一句话：今日时段 + 各游戏等级（不把不同游戏混成一个等级）"""
    w = window_at(cfg, today)
    if not w:
        return ""
    parts = []
    for _key, label, lv in window_levels(w):
        lab, _advice, _col = WINDOW_LEVELS.get(lv, ("", "", ""))
        parts.append(f"{label} {lv}（{lab}）" if lab else f"{label} {lv}")
    if not parts:
        return ""
    return f"今日时段｜{w.get('name', '')}：{' / '.join(parts)}"

def next_windows(cfg, today=None, n=3):
    """未来最近的 n 个时段窗（不含今天所在的那个）"""
    today = today or date.today()
    out = []
    for w in cfg.get("windows") or []:
        s, e = _parse_ymd(w.get("start")), _parse_ymd(w.get("end"))
        if not s or not e or e < today:
            continue
        cur = window_at(cfg, today)
        if cur and w is cur:
            continue
        out.append((s, w))
    out.sort(key=lambda x: x[0])
    return [w for _, w in out[:n]]

def audit_calendar(cfg, today=None, write=True):
    """事件日历自检：覆盖断档、时段重叠、过期事件、待官宣事件、特卖与 D 窗是否对齐。
    返回问题列表（空 = 没问题），有问题的日期落一份报告到 事件巡检\\ 目录。"""
    today = today or date.today()
    issues = []
    wins = []
    for w in cfg.get("windows") or []:
        s, e = _parse_ymd(w.get("start")), _parse_ymd(w.get("end"))
        lvs = window_levels(w)
        if not s or not e:
            issues.append(f"时段窗日期不合法：{w.get('name')}")
        elif e < s:
            issues.append(f"时段窗结束早于开始：{w.get('name')}")
        elif not lvs:
            issues.append(f"时段窗缺少等级：{w.get('name')}")
        else:
            bad = [f"{label} {lv}" for _k, label, lv in lvs if lv not in WINDOW_LEVELS]
            if bad:
                issues.append(f"时段窗等级不认识：{w.get('name')} → {', '.join(bad)}")
            else:
                wins.append((s, e, w))
    wins.sort(key=lambda x: x[0])
    for a, b in zip(wins, wins[1:]):
        if b[0] <= a[1]:
            issues.append(f"时段窗重叠：{a[2].get('name')} 与 {b[2].get('name')}")
        elif (b[0] - a[1]).days > 1:
            issues.append(f"时段窗断档：{a[1]} ~ {b[0]} 之间没有评级")
    if wins:
        if wins[0][0] > today:
            issues.append(f"今天起 {today} ~ {wins[0][0]} 没有时段窗")
        if wins[-1][1] < today + timedelta(days=300):
            issues.append(f"时段窗只排到 {wins[-1][1]}，覆盖不足 300 天")
    # 事件：过期未清、待官宣临近、特卖与 D 窗是否对齐
    for ev in cfg.get("events") or []:
        s, e = _parse_ymd(ev.get("start")), _parse_ymd(ev.get("end"))
        if not s or not e:
            issues.append(f"事件日期不合法：{ev.get('name')}")
            continue
        if e < today - timedelta(days=30):
            issues.append(f"过期事件可归档：{ev.get('name')}（{e} 已结束）")
        if ev.get("unconfirmed") and s >= today and (s - today).days <= 60:
            issues.append(f"待官宣事件临近 60 天，需核实：{ev.get('name')}（{s}）")
        if ev.get("buy_risk") and s >= today:
            hit = []
            for (ws, we, w) in wins:
                if ws <= s <= we:
                    lvset = {lv for _k, _label, lv in window_levels(w)}
                    if "D" in lvset:
                        hit.append(w)
            if not hit:
                issues.append(f"大促事件没有对应 D 窗：{ev.get('name')}（{s} 开幕）")
    if issues and write:
        outdir = os.path.join(HERE, "事件巡检")
        try:
            os.makedirs(outdir, exist_ok=True)
            with open(os.path.join(outdir, f"日历自检_{today:%Y%m%d}.md"), "w", encoding="utf-8") as f:
                f.write(f"# 事件日历自检 {today}\n\n")
                for it in issues:
                    f.write(f"- {it}\n")
        except Exception:
            pass
    return issues

STEAM_EVENTS_URL = "https://partner.steamgames.com/doc/marketing/upcoming_events?l=schinese"
ALL_CATS = ["sticker", "case", "capsule", "souvenir", "music", "skin", "immortal", "dota2"]

def _http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")

def sync_steam_sales(cfg, force=False):
    """从 Steamworks 官方活动页同步四季特卖日期到 events_extra.json。
    只在启动后第一次抓取时跑，24 小时内不重复；失败只记日志，不动原有日历。"""
    g = cfg.get("event_guard") or {}
    if not g.get("auto_sync", True):
        return "off"
    stub = os.path.join(HERE, ".events_sync")
    now = time.time()
    if not force and os.path.exists(stub):
        try:
            with open(stub, "r", encoding="utf-8") as f:
                last = float((f.read() or "0").strip())
            if now - last < 24 * 3600:
                return "skip"
        except Exception:
            pass
    try:
        html = _http_get(STEAM_EVENTS_URL)
    except Exception as ex:
        log(f"事件日历同步失败（网络）：{type(ex).__name__} {ex}")
        try:
            with open(stub, "w", encoding="utf-8") as f:
                f.write(f"{now:.0f}")
        except Exception:
            pass
        return "netfail"
    # 2026-12-07：官方页是带标签的 HTML，正则必须跑在去标签后的纯文本上，
    # 否则档期永远解析出 0 条（之前的“只解析出 0 条”就是这个原因）。
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = text.replace("&nbsp;", " ")
    text = re.sub(r"\s+", " ", text)
    pat = re.compile(
        r"(20\d{2})\s*年\s*(冬季|春季|夏日|秋季)特卖\s*\|\s*"
        r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*[-–—]\s*"
        r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(\d{1,2})\s*日")
    found = {}
    for m in pat.finditer(text):
        _y1, season, sy, sm, sd, ey, em, ed = m.groups()
        try:
            start = date(int(sy), int(sm), int(sd)) + timedelta(days=1)
            end = date(int(ey) if ey else int(sy), int(em), int(ed)) + timedelta(days=1)
        except Exception:
            continue
        found[f"Steam {season}特卖"] = (start, end)
    if len(found) < 2:
        log(f"事件日历同步：官方页只解析出 {len(found)} 条，保留本地日历（需要时让我手工刷新）")
        try:
            with open(stub, "w", encoding="utf-8") as f:
                f.write(f"{now:.0f}")
        except Exception:
            pass
        return "parsefail"
    path = os.path.join(HERE, "events_extra.json")
    doc = {"windows": [], "events": [], "watch": []}
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                doc["windows"] = [x for x in (raw.get("windows") or []) if isinstance(x, dict)]
                doc["events"] = [x for x in (raw.get("events") or []) if isinstance(x, dict)]
                doc["watch"] = raw.get("watch") or []
                doc["note"] = raw.get("note") or ""
            elif isinstance(raw, list):
                doc["windows"] = [x for x in raw if isinstance(x, dict) and x.get("kind") == "window"]
                doc["events"] = [x for x in raw if isinstance(x, dict) and x.get("kind") != "window"]
        except Exception:
            pass

    def _base(n):
        return str(n or "").replace("（待官宣）", "").strip()

    by_name = {_base(it.get("name")): it for it in doc["events"]}
    changed = 0
    for name, (s, e) in sorted(found.items()):
        it = by_name.get(_base(name))
        if it is None:
            doc["events"].append({"name": name, "start": str(s), "end": str(e), "lead": 14, "tail": 7,
                                  "buy_risk": True, "affects": ALL_CATS,
                                  "note": "Steamworks 官方页自动同步"})
            changed += 1
        elif str(it.get("start")) != str(s) or str(it.get("end")) != str(e):
            it["start"], it["end"] = str(s), str(e)
            it["note"] = "Steamworks 官方页已同步，买入窗需复核"
            it.pop("unconfirmed", None)
            changed += 1
        elif it.get("unconfirmed"):
            it.pop("unconfirmed", None)
            changed += 1
    if changed:
        doc["events"] = sorted(doc["events"], key=lambda x: str(x.get("start", "")))
        doc["updated"] = str(date.today())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=2)
            log(f"事件日历已同步：{changed} 处变动（时段窗未动，需人工复核）")
        except Exception as ex:
            log(f"事件日历写回失败：{ex}")
            return "writefail"
    try:
        with open(stub, "w", encoding="utf-8") as f:
            f.write(f"{now:.0f}")
    except Exception:
        pass
    return f"ok:{changed}"

# —— 自有价格轨迹（2026-12-02 新增）——
# 站点给的 1/3/7 日字段和实测对不上：11-29 18:11 卖 3.96 → 12-02 11:51 卖 4.65 实为 +17.4%，
# 同期 p3 只报 +1.5%、p7 报 -0.4%。判级不能建在不可靠的字段上，这里自留一份
# (日期, 名称, 售价, 求购) 轨迹；每次只记当天第一次见到的那一行，一天一行。
_PH_CACHE = None

def _ph_file():
    return os.path.join(HERE, "price_history.csv")

def _ph_load():
    global _PH_CACHE
    if _PH_CACHE is not None:
        return _PH_CACHE
    d = {}
    try:
        with open(_ph_file(), encoding="utf-8-sig", newline="") as fh:
            for rec in csv.DictReader(fh):
                try:
                    d[(rec["name"], rec["date"])] = (float(rec["sell"]), float(rec["buy"]))
                except Exception:
                    continue
    except Exception:
        pass
    _PH_CACHE = d
    return d

def _ph_record(name, sell, buy):
    """当天首见才落盘；同一天不再重复写，避免把文件撑爆。"""
    if not name or not sell or not buy:
        return
    d = _ph_load()
    k = (name, datetime.now().strftime("%Y-%m-%d"))
    if k in d:
        return
    d[k] = (float(sell), float(buy))
    new = not os.path.exists(_ph_file())
    try:
        with open(_ph_file(), "a", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            if new:
                w.writerow(["date", "name", "sell", "buy"])
            w.writerow([k[1], name, round(float(sell), 2), round(float(buy), 2)])
    except Exception:
        pass

def _ph_lookback(name, min_gap=1, max_gap=7):
    """窗口内最早的一条历史 → (gap_days, sell0, buy0)；没有则 None。"""
    d = _ph_load()
    today = datetime.now().date()
    best = None
    for (n, ds), (s, b) in d.items():
        if n != name:
            continue
        try:
            gap = (today - datetime.strptime(ds, "%Y-%m-%d").date()).days
        except Exception:
            continue
        if gap < min_gap or gap > max_gap:
            continue
        if best is None or gap > best[0]:
            best = (gap, s, b)
    return best

def evaluate(row, cfg):
    r = cfg["rules"]
    f = cfg["filter"]
    ratio = ratio_of(row)
    sell = row.get("steamSellPrice") or 0
    buy = row.get("steamBuyPrice") or 0
    vol = row.get("steamTransactionQuantity") or 0
    listing = row.get("steamSellNum") or 0
    p1 = (row.get("priceRatio1") or 0) * 100
    p3 = (row.get("priceRatio3") or 0) * 100
    p7 = (row.get("priceRatio7") or 0) * 100
    p15 = (row.get("priceRatio15") or 0) * 100
    p30 = (row.get("priceRatio30") or 0) * 100
    spread = (sell - buy) / buy * 100 if buy > 0 else None
    # 求购口径的第二比例：分母换成求购价 = “盘口卖不掉、只能砸给求购”的最坏比例。
    # 只做展示与复核，不参与判级（不为个别标的调阈值）。
    ratio_bid = (ratio * sell / buy) if (ratio and sell > 0 and buy > 0) else None
    cushion = 1 - ratio
    inv_days = (listing / vol) if vol else 999
    abs_gap = (sell - buy) if (sell and buy) else None
    _ph_record(row.get("cnName") or "", sell, buy)
    # 薄供快销：绝对价差小 + 一周内能周转 → 便宜的收藏品百分比价差是噪点
    fast_thin = bool(abs_gap is not None
                     and abs_gap <= r.get("s_abs_spread_max", 1.5)
                     and inv_days <= r.get("s_inv_days_fast", 7))

    risks = []
    cap_sp = spread_cap(cfg, row.get(f"{row.get('platform')}SellPrice") or 0)
    if not ratio:
        risks.append("缺比例数据")
    if buy <= 0:
        risks.append("Steam 无求购价")
    if spread is not None and spread > cap_sp and not fast_thin:
        risks.append(f"买卖价差 {spread:.0f}% 过宽（分档上限 {cap_sp:g}%）")
    # 价差外扩：售价在涨但求购不动 = 挂单侧做价，不是需求增长（2026-12-02 新增）
    # 2026-12-05 更正文案：原写"在售被抽走"与实测不符（被拦标在售未降反升），
    # 这里只陈述可核验的三件事：售价涨、求购没跟、价差走阔。
    ph_gap = ph_ask = ph_bid = None
    _prev = _ph_lookback(row.get("cnName") or "")
    if _prev:
        ph_gap, _s0, _b0 = _prev
        if _s0 > 0 and _b0 > 0:
            ph_ask = (sell - _s0) / _s0 * 100
            ph_bid = (buy - _b0) / _b0 * 100
            _widen = ph_ask - ph_bid
            if (ph_ask >= r.get("risk_ask_rise", 10)
                    and _widen >= r.get("risk_spread_widen", 8)):
                risks.append(
                    f"价差外扩：{ph_gap} 天前 卖¥{_s0:.2f}/求购¥{_b0:.2f} → 现 卖¥{sell:.2f}/求购¥{buy:.2f}，"
                    f"售价 {ph_ask:+.1f}% 而求购 {ph_bid:+.1f}%（外扩 {_widen:.1f} 点）："
                    f"涨幅只出在挂单侧，求购没跟，属做价而非需求增长")
    if abs(p1) >= r["risk_p1_exclude"]:
        risks.append(f"1 日异动过大：{p1:+.1f}%")
    if p1 >= r["risk_p1_jump"] and (p1 - p7) >= r["risk_p1_gap"]:
        risks.append(f"追高：今日 {p1:+.1f}%，高出七日均值 {p1 - p7:+.1f} 个点")
    if p3 >= r["risk_p3_hot"]:
        risks.append(f"短期急涨：3 日 {p3:+.1f}%")
    if p1 <= r["risk_p1_fall"] and p1 < p3 / 3:
        risks.append(f"加速下跌：今日 {p1:+.1f}%，快于 3 日均速 {p3/3:+.1f}%/日")
    if p30 > r["risk_p30"]:
        risks.append(f"30 日过热：{p30:+.1f}%")
    if p30 < r["risk_p30_low"]:
        risks.append(f"30 日深跌：{p30:+.1f}%，位置已破位")
    if p15 < r["risk_p15"]:
        risks.append(f"15 日深跌：{p15:+.1f}%")
    if max(0, -p7) / 100 > r["risk_cushion"] * cushion:
        risks.append(f"安全垫占用过高：7 日 {p7:+.1f}%，可用垫子仅 {cushion*100:.0f}%")
    if r["min_price_alert"] and sell < r["min_price_alert"]:
        risks.append(f"价格低于 {r['min_price_alert']} 元")

    q1 = 35 * clamp((0.78 - ratio) / 0.08) if ratio else 0
    q2 = 30 * clamp(1 - abs(p7) / 6)
    q3 = 20 * clamp(vol / 200)
    q4 = 15 if inv_days <= 3 else 10 if inv_days <= 6 else 5 if inv_days <= 10 else 0
    score = q1 + q2 + q3 + q4

    # —— 品类 / 流动性 / 事件（新增） ——
    cat = classify(row)
    cat_cfg = cfg.get("category") or {}
    cat_rules = ((cat_cfg.get("rules") or {}).get(cat) or {}) if cat_cfg.get("enabled", True) else {}
    liq = cfg.get("liquidity") or {}
    notes = []

    warn_inv = liq.get("warn_inv_days", 30)
    deny_inv = liq.get("deny_inv_days", 90)
    warn_spread = liq.get("warn_spread_pct", 8)
    if inv_days > deny_inv:
        risks.append(f"库存周转 {inv_days:.0f} 天，超过 {deny_inv:g} 天硬线")
    elif inv_days > warn_inv:
        notes.append(f"薄盘：库存周转 {inv_days:.0f} 天 > {warn_inv:g} 天")
    if spread is not None and spread > warn_spread + 0.05:
        notes.append(f"价差 {spread:.1f}% > {warn_spread:g}%")

    cap = cat_rules.get("max_grade")
    if cap:
        if cat_rules.get("max_inv_days") and inv_days > cat_rules["max_inv_days"]:
            notes.append(f"{CATEGORY_CN.get(cat, cat)}库存周转 {inv_days:.0f} 天 > 品类上限 "
                         f"{cat_rules['max_inv_days']} 天")
            cap = "B"
        if cat_rules.get("max_spread_pct") and spread is not None and spread > cat_rules["max_spread_pct"] + 0.05:
            if fast_thin:
                notes.append(f"价差 {spread:.1f}% 属薄供结构：绝对差仅 ¥{abs_gap:.2f}、周转 "
                             f"{inv_days:.0f} 天，按快销放行")
            else:
                notes.append(f"{CATEGORY_CN.get(cat, cat)}价差 {spread:.1f}% > 品类上限 "
                             f"{cat_rules['max_spread_pct']}%")
                cap = "B"
    # —— 出货计划（2026-11-24 新增；样本：11/17 3.67 买 → 11/24 6.93 挂、实得 6.03，7 天出手） ——
    exit_cap = r.get("exit_ratio_cap", 0.80)
    off_pct = float(r.get("quote_offset_pct", 1.0))
    exit_days = (r.get("exit_days") or {}).get(cat, r.get("exit_days_default", 10))
    exit_quote = exit_net = exit_ratio = 0.0
    if sell > 0:
        exit_quote = round(sell * (1 - off_pct / 100.0), 2)
        exit_net = exit_quote * SELL_NET_RATE
        exit_ratio = (ratio * sell / exit_quote) if (ratio and exit_quote) else 0.0
    # 出货计划不再写进提示：CS2 有 7 天交易保护，冷却期内根本不能上架，
    # 按“8 天出货”倒推的限价/折扣没有意义（2026-11-26 按用户要求删除）
    if ratio and ratio >= exit_cap:
        notes.append(f"折扣偏贵 {ratio:.3f} ≥ {exit_cap:g}：短打没空间，只能靠涨价兑现")
        cap = "B"

    ev_risk, ev_note = event_flags(cfg, cat)
    # 事件不写进单个饰品的提示：日历统一在面板「事件日历」页看；
    # 只有当这只标的真的处在买入风险窗里，才留一句状态提示
    if ev_risk:
        notes.append("处在事件买入风险窗内（日历见「事件日历」页）")

    # S 软闸：3 日涨过 6% 说明现价已含一段急涨，安全垫变薄，最多给 A（≥10% 仍走硬闸判 D）
    s_p3 = float(r.get("s_p3_max", 6) or 0)

    if risks:
        grade = "D"
    elif (score >= r["s_score"] and ratio <= r["s_ratio_max"]
          and (spread is None or spread <= r["s_spread_max"] or fast_thin)
          and p3 < s_p3):
        grade = "S"
        if fast_thin and (spread is None or spread > r["s_spread_max"]):
            notes.append(f"S 依据：薄供快销（绝对价差 ¥{abs_gap:.2f} ≤ "
                         f"{r.get('s_abs_spread_max', 1.5):g} 元、周转 {inv_days:.0f} 天 ≤ "
                         f"{r.get('s_inv_days_fast', 7):g} 天）")
    elif score >= r["min_score"] and ratio <= r["alert_ratio_max"]:
        grade = "A"
    elif score >= r["b_score"]:
        grade = "B"
    else:
        grade = "C"

    # 1 日涨跌软区间：软上限 ~ 外硬闸之间不剔除，改为降一档 + 写明原因
    grade_raw = grade
    d1_soft = float((cfg.get("runtime") or {}).get("day1_soft_max", 0) or 0)
    d1_hard = float((cfg.get("runtime") or {}).get("day1_abs_max", 0) or 0)
    soft_used = 0.0
    if d1_soft and d1_hard and abs(p1) > d1_soft and abs(p1) <= d1_hard and grade != "D":
        nxt = min(GRADE_ORDER.get(grade, 4) + 1, GRADE_ORDER["C"])
        grade = {v: k for k, v in GRADE_ORDER.items()}[nxt]
        soft_used = abs(p1)
        notes.append(f"1 日 {p1:+.1f}% 在软区间 ±{d1_soft:g}%~±{d1_hard:g}% 内："
                     f"{grade_raw} → {grade} 降一档，不剔除")

    if cap and GRADE_ORDER.get(grade, 9) < GRADE_ORDER.get(cap, 9):
        notes.append(f"品类封顶 {cap}（{CATEGORY_CN.get(cat, cat)}）")
        grade = cap
    if ev_risk:
        if (cfg.get("event_guard") or {}).get("downgrade", False) and grade in ("S", "A"):
            grade = "A" if grade == "S" else "B"
            notes.append("事件窗内降一档：不建议此时新开仓")
        else:
            notes.append("事件窗内，不建议此时新开仓")

    # —— 判定依据（给人看的，不参与评级） ——
    s_gaps = []
    if score < r["s_score"]:
        s_gaps.append(f"评分 {score:.0f} < {r['s_score']:g}")
    if ratio > r["s_ratio_max"]:
        s_gaps.append(f"比例 {ratio:.4f} > {r['s_ratio_max']:g}")
    if spread is not None and spread > r["s_spread_max"] and not fast_thin:
        s_gaps.append(f"价差 {spread:.1f}% > {r['s_spread_max']:g}%")
    if p3 >= s_p3:
        s_gaps.append(f"3日 {p3:+.1f}% ≥ {s_p3:g}%（短期急涨，不给 S）")
    data_note = ""
    try:
        upd = datetime.strptime((row.get("updateTime") or "").strip(), "%Y-%m-%d %H:%M:%S")
        age_min = (datetime.now() - upd).total_seconds() / 60
        if age_min > 20:
            data_note = f"行情已 {age_min:.0f} 分钟未更新，数据可信度下降"
            notes.append(data_note)
    except Exception:
        pass

    res = {
        "grade": grade, "grade_raw": grade_raw, "day1_soft": soft_used,
        "score": score, "risks": risks, "notes": notes,
        "s_gap": "；".join(s_gaps), "data_age_note": data_note,
        "ratio": ratio, "ratio_bid": ratio_bid, "cushion": cushion, "sell": sell, "buy": buy,
        "ph_gap": ph_gap, "ph_ask": ph_ask, "ph_bid": ph_bid,
        "price": row.get(f"{row.get('platform')}SellPrice") or 0,
        "spread": spread, "vol": vol, "listing": listing, "inv_days": inv_days,
        "p1": p1, "p3": p3, "p7": p7, "p15": p15, "p30": p30,
        "category": cat, "cat_cn": CATEGORY_CN.get(cat, cat),
        "event_note": ev_note, "event_risk": ev_risk,
        "grade_cap": cat_rules.get("max_grade"),
        "exit_quote": exit_quote, "exit_net": exit_net, "exit_ratio": exit_ratio,
        "exit_days": exit_days,
        "q": (q1, q2, q3, q4),
    }
    attach_backcheck(row, res, cfg)
    return res

def shape_label(e):
    """把 1/3/7 日的关系翻译成人话"""
    p1, p3, p7 = e["p1"], e["p3"], e["p7"]
    if abs(p7) <= 2 and abs(p3) <= 1.5 and abs(p1) <= 1:
        return "箱体"
    if p7 > 0 and p3 <= p7 and p1 <= p3:
        return "稳定上行"
    if p7 < 0 and abs(p3) <= abs(p7) / 2 and abs(p1) <= abs(p3) / 2 and abs(p1) <= 1:
        return "止跌"
    if p1 > p3 > p7 and p1 >= 3:
        return "加速上行"
    if p1 < p3 < p7 and p1 <= -2:
        return "加速下跌"
    return "中性"

# ---------------- 输出 ----------------
def pad(s, width):
    """按显示宽度补空格（中文算 2 列）"""
    w = sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)
    return s + " " * max(0, width - w)

def fmt_row(row, e, tag=""):
    uplift = (1 / e["ratio"] - 1) * 100 if e["ratio"] else 0
    bk = ""
    if e.get("bk_ratio"):
        bk = (f" | 回溯{e.get('bk_date', '')[5:]} ¥{e.get('bk_buy', 0):.2f}"
              f" 当时{e.get('bk_hist', 0):.4f} 跨期{e['bk_ratio']:.4f}"
              f" 今日{e.get('bk_now_ratio', 0):.4f}({e.get('bk_drift', 0):+.1f}pt)")
    return (f"{tag}[{e['grade']}] {pad(row['cnName'][:15], 30)} {row['platform']:<5} "
            f"r={e['ratio']:.4f} 溢价{uplift:+.0f}%  ¥{e['sell']:.2f}/求购¥{e['buy']:.2f} "
            f"1d{e['p1']:+5.1f}% 3d{e['p3']:+5.1f}% 7d{e['p7']:+5.1f}% "
            f"15d{e['p15']:+6.1f}% 30d{e['p30']:+6.1f}% | {pad(shape_label(e), 10)} "
            f"分{e['score']:.0f} 成交{e['vol']} 在售{e['listing']}" + bk)

def find_powershell():
    # 优先用系统自带的 Windows PowerShell，避免误用其他环境里的 pwsh
    for p in (os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                           r"System32\WindowsPowerShell\v1.0\powershell.exe"),
              r"C:\Program Files\PowerShell\7\pwsh.exe"):
        if os.path.exists(p):
            return p
    for name in ("powershell.exe", "powershell", "pwsh.exe", "pwsh"):
        p = shutil.which(name)
        if p:
            return p
    return None

def _bark_push(title, body):
    """Bark 推送（GitHub Actions 用）。BARK_URL 放环境变量 / GitHub Secrets，
    形如 https://api.day.app/你的key （结尾带不带斜杠都行）。"""
    url = (os.environ.get("BARK_URL") or "").strip().rstrip("/")
    if not url:
        log("Bark 未配置（缺 BARK_URL），跳过推送")
        return False
    q = urllib.parse.urlencode({"group": "guadao", "isArchive": "1"})
    full = "%s/%s/%s?%s" % (url, urllib.parse.quote(title, safe=""),
                            urllib.parse.quote(body, safe=""), q)
    try:
        req = urllib.request.Request(full, headers={"User-Agent": "guadao-monitor/1.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            txt = r.read().decode("utf-8", "ignore")
        if '"code":200' in txt.replace(" ", ""):
            log(f"Bark 已推送：{title}")
            return True
        log(f"Bark 返回异常：{txt[:200]}")
        return False
    except Exception as ex:
        log(f"Bark 推送失败：{type(ex).__name__} {ex}")
        return False

def notify(title, body):
    js = os.path.join(HERE, ".notify.json")
    with open(js, "w", encoding="utf-8") as f:
        json.dump({"title": title, "body": body}, f, ensure_ascii=False)
    if os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("BARK_URL"):
        return _bark_push(title, body)
    ps_exe = find_powershell()
    ps1 = os.path.join(HERE, "通知.ps1")
    if not ps_exe or not os.path.exists(ps1):
        log(f"通知失败：找不到 PowerShell 或 通知.ps1（可把 config 里 notify 设为 false）")
        return False
    try:
        subprocess.Popen([ps_exe, "-NoProfile", "-ExecutionPolicy", "Bypass",
                          "-File", ps1, "-JsonPath", js],
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        log(f"已弹出通知：{title}")
        return True
    except Exception as ex:
        log(f"通知失败：{ex}")
        return False

def load_state():
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_state(st):
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)

def ensure_csv_header(path, header):
    """老文件列头与新表头不一致时，按列名重排升级（缺的列留空、多出的列丢弃）。
    不这么干的话，新代码往老文件里追加多列行，列会整体错位。"""
    try:
        if not os.path.exists(path):
            return
        with open(path, encoding="utf-8-sig", newline="") as f:
            old = next(csv.reader(f), None)
        if not old or old == header:
            return
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, "") for k in header})
        log(f"表头升级 {os.path.basename(path)}：{len(rows)} 行，{len(old)} → {len(header)} 列")
    except Exception as ex:
        log(f"表头升级失败 {path}：{type(ex).__name__} {ex}")

ALERT_HEADER = ["时间", "名称", "平台", "挂刀比例", "Steam售价", "Steam求购",
                "1日%", "3日%", "7日%", "15日%", "30日%",
                "评分", "日成交", "在售", "库存天数", "链接",
                "回溯日", "回溯买入价", "回溯当时折", "回溯跨期折", "回溯漂移pt"]

def write_alert_csv(rows_info):
    ensure_csv_header(ALERT_CSV, ALERT_HEADER)
    new = not os.path.exists(ALERT_CSV)
    with open(ALERT_CSV, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(ALERT_HEADER)
        for row, e in rows_info:
            w.writerow([f"{datetime.now():%Y-%m-%d %H:%M:%S}", row["cnName"], row["platform"],
                        f"{e['ratio']:.4f}", f"{e['sell']:.2f}", f"{e['buy']:.2f}",
                        f"{e['p1']:.1f}", f"{e['p3']:.1f}", f"{e['p7']:.1f}",
                        f"{e['p15']:.1f}", f"{e['p30']:.1f}", f"{e['score']:.0f}",
                        e["vol"], e["listing"], f"{e['inv_days']:.1f}",
                        f"https://smis.club/commodity/{row['id']}",
                        e.get("bk_date", ""),
                        f"{e['bk_buy']:.2f}" if e.get("bk_buy") else "",
                        f"{e.get('bk_hist', 0):.4f}" if e.get("bk_ratio") else "",
                        f"{e['bk_ratio']:.4f}" if e.get("bk_ratio") else "",
                        f"{e['bk_drift']:+.1f}" if e.get("bk_ratio") else ""])

SNAPSHOT_HEADER = ["时间", "名称", "品类", "平台", "游戏", "等级", "评分", "挂刀比例",
                   "Steam售价", "Steam求购", "价差%", "1日", "3日", "7日", "15日", "30日",
                   "日成交", "在售", "库存天", "风险", "提示", "事件", "链接",
                   "回溯日", "回溯买入价", "回溯当时折", "回溯跨期折", "回溯漂移pt"]

def snapshot_dir(cfg):
    d = ((cfg.get("runtime") or {}).get("snapshot_dir") or "").strip()
    if not d:
        d = os.path.join(os.path.expanduser("~"), "Desktop", "挂刀数据", "每日快照")
    try:
        os.makedirs(d, exist_ok=True)
        return d
    except Exception as ex:
        log(f"快照目录建不了：{d} {ex}")
        return None

def snapshot_tick(cfg):
    """判断本轮该不该落一份样本；该落就记下时间戳并返回目录，否则返回 None"""
    rt = cfg.get("runtime") or {}
    if not rt.get("snapshot_enabled", True):
        return None
    d = snapshot_dir(cfg)
    if not d:
        return None
    stub = os.path.join(d, ".last_snapshot")
    now = time.time()
    gap = float(rt.get("snapshot_interval_minutes", 60)) * 60
    if gap > 0:
        try:
            if os.path.exists(stub):
                with open(stub, "r", encoding="utf-8") as f:
                    last = float((f.read() or "0").strip())
                if now - last < gap:
                    return None
        except Exception:
            pass
    try:
        with open(stub, "w", encoding="utf-8") as f:
            f.write(f"{now:.0f}")
    except Exception:
        pass
    return d

def append_snapshot(rows_info, cfg, d=None):
    """把整张候选表按间隔追加到当天快照 CSV，攒长期样本"""
    if not rows_info:
        return 0
    d = d or snapshot_tick(cfg)
    if not d:
        return 0
    path = os.path.join(d, f"快照_{datetime.now():%Y-%m-%d}.csv")
    ensure_csv_header(path, SNAPSHOT_HEADER)
    new = not os.path.exists(path)
    try:
        with open(path, "a", newline="", encoding="utf-8-sig") as f:
            w = csv.writer(f)
            if new:
                w.writerow(SNAPSHOT_HEADER)
            for row, e in rows_info:
                w.writerow([
                    f"{datetime.now():%Y-%m-%d %H:%M:%S}", row.get("cnName", ""),
                    e.get("cat_cn", ""), row.get("platform", ""), row.get("game", ""),
                    e.get("grade", ""), f"{e.get('score', 0):.0f}", f"{e.get('ratio', 0):.4f}",
                    f"{e.get('sell', 0):.2f}", f"{e.get('buy', 0):.2f}",
                    "" if e.get("spread") is None else f"{e['spread']:.1f}",
                    f"{e.get('p1', 0):.1f}", f"{e.get('p3', 0):.1f}", f"{e.get('p7', 0):.1f}",
                    f"{e.get('p15', 0):.1f}", f"{e.get('p30', 0):.1f}",
                    e.get("vol", 0), e.get("listing", 0), f"{e.get('inv_days', 0):.1f}",
                    "；".join(e.get("risks") or []), "；".join(e.get("notes") or []),
                    e.get("event_note", ""), f"https://smis.club/commodity/{row.get('id')}",
                    e.get("bk_date", ""),
                    f"{e['bk_buy']:.2f}" if e.get("bk_buy") else "",
                    f"{e.get('bk_hist', 0):.4f}" if e.get("bk_ratio") else "",
                    f"{e['bk_ratio']:.4f}" if e.get("bk_ratio") else "",
                    f"{e['bk_drift']:+.1f}" if e.get("bk_ratio") else "",
                ])
    except Exception as ex:
        log(f"快照写入失败：{ex}")
        return 0
    log(f"已写入快照 {path}（{len(rows_info)} 条）")
    return 1

# ---------------- 入口外采样（近失候选，2026-11-25 新增） ----------------
NEAR_HEADER = ["时间", "探测带", "名称", "品类", "平台", "游戏", "挂刀比例", "评分", "等级",
               "Steam售价", "Steam求购", "价差%", "1日", "3日", "7日", "15日", "30日",
               "日成交", "在售", "库存天", "卡在哪", "链接"]
FUNNEL_HEADER = ["时间", "探测带", "取回行数", "比例出界", "日成交不足", "7日出界",
                 "价差过宽", "价格出界", "全通过", "备注"]

def entry_check(row, cfg, day1_max=0):
    """看这一行被现行 filter 的哪几道入口挡住；价差用分档口径"""
    f = cfg["filter"]
    gaps, flags = [], {}
    ratio = ratio_of(row)
    price = row.get(f"{row.get('platform')}SellPrice") or 0
    vol = row.get("steamTransactionQuantity") or 0
    p1 = (row.get("priceRatio1") or 0) * 100
    p7 = (row.get("priceRatio7") or 0) * 100
    sell = row.get("steamSellPrice") or 0
    buy = row.get("steamBuyPrice") or 0
    flags["ratio"] = bool(ratio) and not (f["ratio_min"] <= ratio <= f["ratio_max"])
    if flags["ratio"]:
        gaps.append(f"入口·比例 {ratio:.4f} 在 {f['ratio_min']:g}~{f['ratio_max']:g} 之外")
    flags["vol"] = vol < f["min_steam_volume"]
    if flags["vol"]:
        gaps.append(f"入口·日成交 {vol} < {f['min_steam_volume']}")
    flags["week"] = not (f["week_change_min"] <= p7 <= f["week_change_max"])
    if flags["week"]:
        gaps.append(f"入口·7日 {p7:+.1f}% 在 {f['week_change_min']:g}~{f['week_change_max']:g}% 之外")
    flags["spread"] = False
    if buy > 0 and sell > 0:
        spread = (sell - buy) / buy * 100
        cap = spread_cap(cfg, price)
        flags["spread"] = spread > cap + 0.05
        if flags["spread"]:
            gaps.append(f"入口·价差 {spread:.1f}% > 分档 {cap:g}%")
    flags["price"] = bool(price) and not (f["min_price"] <= price <= f["max_price"])
    if flags["price"]:
        gaps.append(f"入口·平台价 {price:.2f} 在 {f['min_price']:g}~{f['max_price']:g} 元之外")
    soft = float((cfg.get("runtime") or {}).get("day1_soft_max", 0) or 0)
    if day1_max and abs(p1) > day1_max:
        gaps.append(f"入口·|1日| {abs(p1):.1f}% > 硬闸 {day1_max:g}%")
    elif soft and abs(p1) > soft:
        flags["day1_soft"] = abs(p1)   # 软区间：不挡，只降级（降级在 evaluate 里做）
    return gaps, flags

def fetch_probe(cfg, probe):
    """按探测带改口径取数（只放宽，用于看入口外还有什么）"""
    f = dict(cfg["filter"])
    for k, v in probe.items():
        if k in ("tag", "max_pages"):
            continue
        f[k] = v
    pages = int(probe.get("max_pages", 2))
    rows = []
    for p in range(1, pages + 1):
        j = api_post("/commodity/exchange", build_payload({"filter": f}, p))
        if j.get("code") != 200:
            log(f"近失探测 {probe.get('tag')} 返回异常 code={j.get('code')}")
            break
        page_rows = extract_page_rows(j)
        rows.extend(page_rows)
        if len(page_rows) < 50:
            break
    return rows

def append_near_miss(graded, cfg, d=None):
    """把入口外的候选按探测带采样记录，附「卡在哪」；同时记一份漏斗计数"""
    nm = cfg.get("near_miss") or DEFAULT_CONFIG["near_miss"]
    if not nm.get("enabled", True):
        return 0
    probes = nm.get("probes") or []
    if not probes:
        return 0
    d = d or snapshot_tick(cfg)
    if not d:
        return 0
    f = cfg["filter"]
    inpool = {f"{row.get('id')}-{row.get('platform')}" for row, _ in graded}
    seen = set()
    day1_max = float((cfg.get("runtime") or {}).get("day1_abs_max", 0) or 0)
    cap = int(nm.get("max_rows", 60))
    floor = float(nm.get("score_floor", 45))
    pick, funnel = [], []
    for probe in probes:
        tag = probe.get("tag") or "探测"
        try:
            rows = fetch_probe(cfg, probe)
        except Exception as ex:
            funnel.append([f"{datetime.now():%Y-%m-%d %H:%M:%S}", tag, 0, 0, 0, 0, 0, 0, 0,
                           f"抓取失败：{type(ex).__name__}"])
            continue
        cnt = dict(ratio=0, vol=0, week=0, spread=0, price=0, ok=0)
        for row in rows:
            key = f"{row.get('id')}-{row.get('platform')}"
            if key in inpool or key in seen:
                continue
            seen.add(key)
            gaps, flags = entry_check(row, cfg, day1_max)
            for k in ("ratio", "vol", "week", "spread", "price"):
                if flags.get(k):
                    cnt[k] += 1
            if not gaps:
                cnt["ok"] += 1
            e = evaluate(row, cfg)
            if gaps and e["score"] < floor:
                continue
            pick.append((len(gaps), -e["score"], tag, row, e, gaps))
        funnel.append([f"{datetime.now():%Y-%m-%d %H:%M:%S}", tag, len(rows),
                       cnt["ratio"], cnt["vol"], cnt["week"], cnt["spread"], cnt["price"],
                       cnt["ok"], ""])
    pick.sort(key=lambda t: (t[0], t[1]))
    full_pick = pick[:]          # 高频名额要看全量候选，不能被原始流水的 60 条上限截掉
    pick = pick[:cap]
    if pick:
        path = os.path.join(d, f"近失_{datetime.now():%Y-%m-%d}.csv")
        new = not os.path.exists(path)
        try:
            with open(path, "a", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(NEAR_HEADER)
                for _, _, tag, row, e, gaps in pick:
                    w.writerow([
                        f"{datetime.now():%Y-%m-%d %H:%M:%S}", tag, row.get("cnName", ""),
                        e.get("cat_cn", ""), row.get("platform", ""), row.get("game", ""),
                        f"{e.get('ratio', 0):.4f}", f"{e.get('score', 0):.0f}", e.get("grade", ""),
                        f"{e.get('sell', 0):.2f}", f"{e.get('buy', 0):.2f}",
                        "" if e.get("spread") is None else f"{e['spread']:.1f}",
                        f"{e.get('p1', 0):.1f}", f"{e.get('p3', 0):.1f}", f"{e.get('p7', 0):.1f}",
                        f"{e.get('p15', 0):.1f}", f"{e.get('p30', 0):.1f}",
                        e.get("vol", 0), e.get("listing", 0), f"{e.get('inv_days', 0):.1f}",
                        "；".join(gaps) or "入口全通过（未入池：可能被分页漏掉）",
                        f"https://smis.club/commodity/{row.get('id')}",
                    ])
        except Exception as ex:
            log(f"近失写入失败：{ex}")
    try:
        near_track_record(full_pick, cfg)
    except Exception as ex:
        log(f"近失跟踪写入出错：{type(ex).__name__} {ex}")
    if funnel:
        path = os.path.join(d, f"漏斗_{datetime.now():%Y-%m-%d}.csv")
        new = not os.path.exists(path)
        try:
            with open(path, "a", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(FUNNEL_HEADER)
                w.writerows(funnel)
        except Exception as ex:
            log(f"漏斗写入失败：{ex}")
    if pick:
        log(f"近失采样 {len(pick)} 条，漏斗 {len(funnel)} 组")
    return len(pick)

def record_samples(graded, cfg):
    """一轮只落一次样本：候选快照 + 入口外近失 + 成交跟踪"""
    if not graded:
        return 0
    d = snapshot_tick(cfg)
    if not d:
        return 0
    n = append_snapshot(graded, cfg, d)
    append_near_miss(graded, cfg, d)
    try:
        track_record(graded, cfg)
        track_recheck(cfg)
    except Exception as ex:
        log(f"成交跟踪出错：{type(ex).__name__} {ex}")
    try:
        near_track_recheck(cfg)
    except Exception as ex:
        log(f"近失跟踪回查出错：{type(ex).__name__} {ex}")
    return n

# ---------------- 成交跟踪闭环（2026-11-25 新增） ----------------
TRACK_HEADER = ["记录日", "检查日", "名称", "品类", "平台", "游戏", "等级", "评分", "挂刀比例",
                "成本", "Steam售价", "挂价", "预期实得", "期间最高价", "检查日价",
                "是否触及", "实得/现值", "收益率", "id", "状态", "回查日", "链接",
                "回溯当时折", "回溯跨期折", "回溯买入价",
                "解冻日价", "解冻日实得", "解冻日收益率", "解冻守价"]

KLINE_BUDGET_SEC = float(os.environ.get("KLINE_BUDGET_SEC", "90") or 90)
_KLINE_BUDGET_END = None
_KLINE_BUDGET_NOTICE = False

def kline_series(cid, platform="steam", timeout=10, retries=1):
    """取日线的 (时间戳ms, 收盘价) 序列；取不到返回 []。
    2027-01-02 加固：单轮所有日线请求共享 90 秒时间预算（KLINE_BUDGET_SEC 可覆盖），
    单次超时 10s、最多重试 1 次；预算用尽就跳过剩余日线，避免上游卡死把整轮采样拖到
    GitHub Actions 10 分钟超时（2027-01-01 因此有 24 轮被取消、只采到 146 轮）。"""
    global _KLINE_BUDGET_END, _KLINE_BUDGET_NOTICE
    if _KLINE_BUDGET_END is None:
        _KLINE_BUDGET_END = time.monotonic() + KLINE_BUDGET_SEC
    query = "id=%s&platform=%s" % (cid, platform)
    for attempt in range(retries + 1):
        remain = _KLINE_BUDGET_END - time.monotonic()
        if remain <= 0.5:
            if not _KLINE_BUDGET_NOTICE:
                log("日线时间预算 %.0fs 用尽，跳过剩余日线，下轮继续" % KLINE_BUDGET_SEC)
                _KLINE_BUDGET_NOTICE = True
            return []
        call_timeout = max(0.5, min(timeout, remain))
        try:
            h = auth_headers("GET", "/commodity/history/kline", query, "")
            headers = {
                "Accept": "application/json",
                "Origin": "https://smis.club",
                "Referer": "https://smis.club/commodity/%s" % cid,
                "Auth": h["Auth"],
                "Auth2": AUTH2,
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                               "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
            }
            req = urllib.request.Request(
                "%s/commodity/history/kline?%s" % (API_BASE, query),
                headers=headers)
            with urllib.request.urlopen(req, timeout=call_timeout) as r:
                _sync_server_date(r.headers.get("Date"))
                d = json.loads(r.read().decode("utf-8")).get("data") or []
            if not d or len(d) < 3:
                return []
            ts, close = d[0], d[4]
            return [(ts[i], close[i]) for i in range(min(len(ts), len(close))) if close[i]]
        except Exception as ex:
            remain = _KLINE_BUDGET_END - time.monotonic()
            if attempt < retries and remain > 1.0:
                time.sleep(min(0.8 * (attempt + 1), max(0.0, remain - 0.5)))
                continue
            log("日线取不到（跟踪）：id=%s %s" % (cid, type(ex).__name__))
            return []

def _close_on_series(series, day_s):
    """日线里指定日期（本地时区）的收盘价；没有返回 None。
    成交跟踪只认“解冻日当天”的价格——冷却期内的任何高点都不能算卖出。"""
    if not series or not day_s:
        return None
    vals = []
    for ts, c in series:
        try:
            if datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d") == day_s:
                vals.append(float(c))
        except Exception:
            continue
    return vals[-1] if vals else None

# ---------------- 冷却期回溯（2026-11-26 新增） ----------------
# 2026-11-30 用户确认：Dota2 与 CS2 一样有 7 天冷却，短于 7 天不可能上架，dota2 由 0 改为 7
COOLDOWN_DAYS = {"csgo": 7, "cs2": 7, "dota2": 7}
_BK_CACHE = {}

def _daily_closes(cid, platform):
    """某平台日线收盘价 {日期: 价}；当天内缓存，避免每轮重复请求"""
    key = (str(cid), str(platform), date.today().isoformat())
    if key in _BK_CACHE:
        return _BK_CACHE[key]
    prices = {}
    for ts, c in kline_series(cid, platform):
        try:
            prices[datetime.fromtimestamp(ts / 1000).strftime("%Y-%m-%d")] = float(c)
        except Exception:
            continue
    _BK_CACHE[key] = prices
    return prices

def _close_on_or_before(prices, target, lookback=3):
    """取 target 当天或往前 lookback 天内最近一天的收盘价"""
    for i in range(lookback + 1):
        k = (target - timedelta(days=i)).strftime("%Y-%m-%d")
        if k in prices:
            return prices[k], k
    return None, ""

def attach_backcheck(row, e, cfg):
    """S/A 标的回溯冷却期前的平台买入价，算“到底多少折”。
    口径与主比例完全一致：平台价 ÷ (Steam 最低在售 × 0.86956)。
    CS2 买完 7 天不能上架 Steam 市场，所以“7 天前买入 + 今天卖出”才是一轮完整周期；
    这条线能看出折扣是长期存在，还是最近几天才冒出来的（后者复现性差）。"""
    e.setdefault("bk_ratio", 0.0)
    bc = cfg.get("backcheck") or {}
    if not bc.get("enabled", True):
        return e
    if e.get("grade") not in (bc.get("grades") or ["S", "A"]):
        return e
    plat = (row.get("platform") or "").lower()
    ok_plats = [str(p).lower() for p in (bc.get("platforms") or ["buff", "c5", "eco", "uuyp"])]
    if plat not in ok_plats:
        e["bk_note"] = f"{plat} 不在回溯白名单，跳过"
        return e
    days = int(bc.get("days", 7) or 7)
    net = (e.get("sell") or 0) * SELL_NET_RATE
    if net <= 0:
        return e
    try:
        prices = _daily_closes(row.get("id"), plat)
    except Exception as ex:
        log(f"回溯日线失败：{row.get('cnName')} {type(ex).__name__}")
        prices = {}
    if not prices:
        e["bk_note"] = f"{plat} 无日线，回溯跳过"
        return e
    p_back, d_back = _close_on_or_before(prices, date.today() - timedelta(days=days))
    p_now, d_now = _close_on_or_before(prices, date.today(), lookback=1)
    if not p_back:
        e["bk_note"] = f"{plat} 日线不足 {days} 天，回溯跳过"
        return e
    # Steam 端同一时点：用来把“折扣变化”和“Steam 端涨跌”分开看
    s_prices = _daily_closes(row.get("id"), "steam")
    s_back, _ = _close_on_or_before(s_prices, date.today() - timedelta(days=days))
    s_now, _ = _close_on_or_before(s_prices, date.today(), lookback=1)
    s_back = s_back or (e.get("sell") or 0)
    s_now = s_now or (e.get("sell") or 0)
    net_now = s_now * SELL_NET_RATE
    net_back = s_back * SELL_NET_RATE
    if net_now <= 0 or net_back <= 0:
        return e
    today_ratio = (p_now / net_now) if p_now else (e.get("ratio") or 0)   # 今日折
    hist_ratio = p_back / net_back                                        # 7 日前当时几折
    back_ratio = p_back / net_now                                         # 7 日前买入、今天卖（跨冷却实收）
    drift = (today_ratio - hist_ratio) * 100                              # + = 今天折扣变差
    cd = COOLDOWN_DAYS.get((row.get("game") or "").strip().lower(), 0)
    e.update({
        "bk_date": d_back, "bk_buy": round(p_back, 2),
        "bk_ratio": back_ratio, "bk_hist": hist_ratio,
        "bk_now_ratio": today_ratio, "bk_drift": drift,
        "bk_cd": cd, "bk_plat": plat,
        "bk_steam_back": round(s_back, 2), "bk_steam_now": round(s_now, 2),
        "bk_list_date": (date.today() + timedelta(days=cd)).strftime("%m-%d") if cd else "",
    })
    cap = float(((cfg.get("rules") or {}).get("alert_ratio_max", 0.76)) or 0.76)
    if hist_ratio > cap and (e.get("ratio") or 0) <= cap:
        e["notes"].append(
            f"7 日前当时 {hist_ratio:.4f}（{d_back} {plat} ¥{p_back:.2f} / Steam ¥{s_back:.2f}）"
            f"高于上限 {cap:g}：这个折是最近 {days} 天新出来的，复现性待观察")
    return e

def track_path(cfg):
    d = snapshot_dir(cfg)
    return os.path.join(d, "成交跟踪.csv") if d else None

def track_record(graded, cfg):
    """把 S/A 级记进台账，到期自动回查。
    同一标的同一天只留一行；当天档位升级（A→S）时把该行改成更高的档，不另开一行。"""
    tr = cfg.get("track") or {}
    if not tr.get("enabled", True):
        return 0
    path = track_path(cfg)
    if not path:
        return 0
    grades = set(tr.get("grades") or ["S", "A"])
    days = int(tr.get("days", 7))
    off = float((cfg.get("rules") or {}).get("quote_offset_pct", 1.0))
    today = datetime.now().strftime("%Y-%m-%d")
    rows = []
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
        except Exception:
            rows = []
    idx = {f"{r.get('id')}|{r.get('平台')}|{r.get('记录日')}": i for i, r in enumerate(rows)}
    added = upgraded = 0
    for row, e in graded:
        if e.get("grade") not in grades:
            continue
        key = f"{row.get('id')}|{row.get('platform')}|{today}"
        grade = e.get("grade", "")
        cost = round(e["ratio"] * e["sell"] * SELL_NET_RATE, 2) if e.get("ratio") else 0
        ask = round(e["sell"] * (1 - off / 100.0), 2)
        net = round(ask * SELL_NET_RATE, 2)
        check = (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d")
        if key in idx:
            old = rows[idx[key]]
            if GRADE_ORDER.get(grade, 9) < GRADE_ORDER.get(old.get("等级"), 9):
                old.update({
                    "检查日": check, "等级": grade, "评分": f"{e['score']:.0f}",
                    "挂刀比例": f"{e['ratio']:.4f}", "成本": f"{cost:.2f}",
                    "Steam售价": f"{e['sell']:.2f}", "挂价": f"{ask:.2f}",
                    "预期实得": f"{net:.2f}", "状态": "待回查",
                })
                upgraded += 1
            continue
        idx[key] = len(rows)
        rows.append(dict(zip(TRACK_HEADER, [
            today, check, row.get("cnName", ""), e.get("cat_cn", ""),
            row.get("platform", ""), row.get("game", ""), grade,
            f"{e['score']:.0f}", f"{e['ratio']:.4f}", f"{cost:.2f}",
            f"{e['sell']:.2f}", f"{ask:.2f}", f"{net:.2f}",
            "", "", "", "", "", row.get("id"), "待回查", "",
            f"https://smis.club/commodity/{row.get('id')}",
            f"{e.get('bk_hist', 0):.4f}" if e.get("bk_ratio") else "",
            f"{e['bk_ratio']:.4f}" if e.get("bk_ratio") else "",
            f"{e['bk_buy']:.2f}" if e.get("bk_buy") else ""])))
        added += 1
    if not added and not upgraded:
        return 0
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=TRACK_HEADER, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)
    except Exception as ex:
        log(f"跟踪写入失败：{ex}")
        return 0
    if added:
        log(f"新增跟踪 {added} 条（{days} 天后回查）")
    if upgraded:
        log(f"跟踪台账当日升级 {upgraded} 条（改记更高档）")
    return added + upgraded

def track_recheck(cfg):
    """回查到期的记录：拉日线，看期间价格有没有碰到挂价，算出实得/现值"""
    tr = cfg.get("track") or {}
    if not tr.get("enabled", True):
        return 0
    path = track_path(cfg)
    if not path or not os.path.exists(path):
        return 0
    stub = os.path.join(os.path.dirname(path), ".last_track_recheck")
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        if os.path.exists(stub):
            with open(stub, encoding="utf-8") as f:
                if (f.read() or "").strip() == today:
                    return 0
    except Exception:
        pass
    try:
        with open(path, encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    except Exception:
        return 0
    changed = 0
    for r in rows:
        if (r.get("状态") or "") != "待回查" or (r.get("检查日") or "") > today:
            continue
        series = kline_series(r.get("id"))
        if not series:
            continue
        try:
            rec_ms = int(datetime.strptime(r.get("记录日") or "", "%Y-%m-%d").timestamp() * 1000)
        except Exception:
            continue
        seg = [c for ts, c in series if ts >= rec_ms - 86400000]
        if not seg:
            continue
        hi, now_c = max(seg), seg[-1]
        try:
            ask = float(r.get("挂价") or 0)
            cost = float(r.get("成本") or 0)
        except Exception:
            continue
        hit = bool(ask) and hi >= ask - 1e-9
        realized = ask * SELL_NET_RATE if hit else now_c * SELL_NET_RATE
        r["期间最高价"] = f"{hi:.2f}"
        r["检查日价"] = f"{now_c:.2f}"
        r["是否触及"] = "是" if hit else "否"
        r["实得/现值"] = f"{realized:.2f}"
        r["收益率"] = f"{(realized / cost - 1) * 100:+.1f}%" if cost else ""
        # 2026-12-06 新增：解冻日口径。冷却期内不能上架，只有“检查日当天”的价格才算数
        d7 = _close_on_series(series, r.get("检查日") or "")
        if d7 is not None:
            hold7 = d7 >= ask - 1e-9
            realized7 = min(ask, d7) * SELL_NET_RATE
            r["解冻日价"] = f"{d7:.2f}"
            r["解冻日实得"] = f"{realized7:.2f}"
            r["解冻日收益率"] = f"{(realized7 / cost - 1) * 100:+.1f}%" if cost else ""
            r["解冻守价"] = "是" if hold7 else "否"
        r["状态"] = "已回查"
        r["回查日"] = today
        changed += 1
    if changed:
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=TRACK_HEADER, extrasaction="ignore")
                w.writeheader()
                for r in rows:
                    w.writerow(r)
        except Exception as ex:
            log(f"跟踪回写失败：{ex}")
            return 0
        log(f"跟踪回查完成 {changed} 条")
    try:
        with open(stub, "w", encoding="utf-8") as f:
            f.write(today)
    except Exception:
        pass
    return changed

# ---------------- 近失前瞻跟踪（2026-12-06 新增） ----------------
# 目的：入口拦掉的样本也要有“7 天后能不能卖、卖多少”的标签，否则阈值只能拍脑袋。
# 只记录、不提醒、不占候选池；每天限额，避免给 smis.club 加频。
NEAR_TRACK_HEADER = ["记录日", "检查日", "批次", "名称", "品类", "平台", "游戏", "等级", "评分",
                     "挂刀比例", "成本", "Steam售价", "挂价", "7日后价", "7日后实得",
                     "收益率", "守价", "卡在哪", "id", "状态", "回查日", "链接",
                     "同id次数", "首次记录日", "选取"]

def near_track_path(cfg):
    d = snapshot_dir(cfg)
    return os.path.join(d, "近失跟踪.csv") if d else None

def near_track_record(pick, cfg):
    """把当天被入口拦下的近失样本记进前瞻台账：一天最多 N 条，按评分从高到低。
    口径与成交跟踪一致：成本=比例×Steam售价×0.86956，挂价=Steam售价×(1-1%)。
    这里只记“假想买入”，不提醒、不占候选池。
    2026-12-06：同一标的每次批次出现都记一行，不按天合并；另记同id次数/首次记录日，供专项统计。"""
    nm = cfg.get("near_miss") or {}
    if not nm.get("enabled", True) or not nm.get("track_enabled", True):
        return 0
    try:
        per_day = int(nm.get("track_max_per_day", 20) or 0)
    except Exception:
        per_day = 20
    if per_day <= 0:
        return 0
    days = int(nm.get("track_days", 7) or 7)
    path = near_track_path(cfg)
    if not path:
        return 0
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    rows = []
    if os.path.exists(path):
        ensure_csv_header(path, NEAR_TRACK_HEADER)
        rows = _rows_of(path)
    total_today = sum(1 for r in rows if (r.get("记录日") or "") == today)
    room_total = per_day - total_today
    if room_total <= 0:
        return 0
    # 2026-12-06：上午/晚上各一批，批次上限与全天上限同时生效
    slots = nm.get("track_slots") or [[9, 13, 10], [18, 23, 10]]
    label, slot_cap = "", 0
    for i, s in enumerate(slots):
        try:
            a, b, c = int(s[0]), int(s[1]), int(s[2])
        except Exception:
            continue
        if a <= now.hour < b:
            label = ("上午" if i == 0 else "晚上" if i == 1 else f"第{i+1}批")
            slot_cap = c
            break
    if not label or slot_cap <= 0:
        return 0
    slot_have = sum(1 for r in rows if (r.get("记录日") or "") == today
                    and (r.get("批次") or "") == label)
    room = min(room_total, slot_cap - slot_have)
    if room <= 0:
        return 0
    idx = {f"{r.get('id')}|{r.get('平台')}|{r.get('记录日')}|{r.get('批次')}" for r in rows}
    off = float((cfg.get("rules") or {}).get("quote_offset_pct", 1.0))
    cand = []
    for item in pick or []:
        try:
            _, _, _, row, e, gaps = item
        except Exception:
            continue
        if not gaps:          # 入口全通过的不算被拦，避免和成交跟踪重复
            continue
        if not e.get("ratio") or not e.get("sell"):
            continue
        cand.append((row, e, gaps))
    # 先滤掉本批已经记过的，再分“高频/评分”两条队列
    cand = [t for t in cand
            if f"{t[0].get('id')}|{t[0].get('platform')}|{today}|{label}" not in idx]
    score_cands = sorted(cand, key=lambda t: (-(t[1].get("score") or 0),
                                              len(t[2]), t[1].get("ratio") or 9))
    try:
        freq_slots = int(nm.get("track_freq_slots", 3) or 0)
    except Exception:
        freq_slots = 3
    try:
        freq_days = int(nm.get("track_freq_lookback_days", 14) or 14)
    except Exception:
        freq_days = 14
    try:
        freq_min = int(nm.get("track_freq_min_count", 2) or 2)
    except Exception:
        freq_min = 2
    freq = _near_raw_stats(os.path.dirname(path), freq_days) if freq_slots > 0 else {}
    freq_cands = [t for t in cand
                  if freq.get(str(t[0].get("id")), {}).get("n", 0) >= freq_min]
    freq_cands.sort(key=lambda t: (-freq.get(str(t[0].get("id")), {}).get("n", 0),
                                   -(t[1].get("score") or 0), len(t[2])))
    ordered, picked = [], set()
    for t in freq_cands[:min(freq_slots, room)]:
        k = f"{t[0].get('id')}|{t[0].get('platform')}"
        if k in picked:
            continue
        picked.add(k)
        ordered.append(("高频", t))
    for t in score_cands:
        if len(ordered) >= room:
            break
        k = f"{t[0].get('id')}|{t[0].get('platform')}"
        if k in picked:
            continue
        picked.add(k)
        ordered.append(("评分", t))
    added = added_freq = 0
    for lane, (row, e, gaps) in ordered:
        rid = row.get("id")
        key = f"{rid}|{row.get('platform')}|{today}|{label}"
        if key in idx:
            continue
        cost = round(e["ratio"] * e["sell"] * SELL_NET_RATE, 2)
        if cost <= 0:
            continue
        ask = round(e["sell"] * (1 - off / 100.0), 2)
        same = [r for r in rows if str(r.get("id")) == str(rid)]
        nth = len(same) + 1
        first = min((r.get("记录日") or today) for r in same) if same else today
        idx.add(key)
        rows.append({
            "记录日": today,
            "检查日": (datetime.now() + timedelta(days=days)).strftime("%Y-%m-%d"),
            "批次": label,
            "名称": row.get("cnName", ""), "品类": e.get("cat_cn", ""),
            "平台": row.get("platform", ""), "游戏": row.get("game", ""),
            "等级": e.get("grade", ""), "评分": f"{e.get('score', 0):.0f}",
            "挂刀比例": f"{e['ratio']:.4f}", "成本": f"{cost:.2f}",
            "Steam售价": f"{e['sell']:.2f}", "挂价": f"{ask:.2f}",
            "卡在哪": "；".join(gaps),
            "id": row.get("id"), "状态": "待回查",
            "链接": f"https://smis.club/commodity/{row.get('id')}",
            "同id次数": str(nth), "首次记录日": first, "选取": lane,
        })
        added += 1
        if lane == "高频":
            added_freq += 1
    if not added:
        return 0
    try:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=NEAR_TRACK_HEADER, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow(r)
    except Exception as ex:
        log(f"近失跟踪写入失败：{ex}")
        return 0
    log(f"近失跟踪新增 {added} 条（{label}批，高频 {added_freq} · 评分 {added - added_freq}，"
        f"{days} 天后回查，今日上限 {per_day}）")
    try:
        near_track_summary(cfg)
    except Exception as ex:
        log(f"近失汇总出错：{type(ex).__name__} {ex}")
    return added

def near_track_recheck(cfg):
    """近失台账到期回查：只看解冻日当天收盘价。
    收益率 = min(挂价, 解冻日价)×0.86956 ÷ 成本 − 1，即“当时真买、第 7 天卖”的假想收益。"""
    nm = cfg.get("near_miss") or {}
    if not nm.get("track_enabled", True):
        return 0
    path = near_track_path(cfg)
    if not path or not os.path.exists(path):
        return 0
    stub = os.path.join(os.path.dirname(path), ".last_near_recheck")
    today = datetime.now().strftime("%Y-%m-%d")
    try:
        if os.path.exists(stub):
            with open(stub, encoding="utf-8") as f:
                if (f.read() or "").strip() == today:
                    return 0
    except Exception:
        pass
    rows = _rows_of(path)
    try:
        limit = int(nm.get("track_recheck_max", 30) or 30)
    except Exception:
        limit = 30
    changed = 0
    for r in rows:
        if (r.get("状态") or "") != "待回查" or (r.get("检查日") or "") > today:
            continue
        if changed >= limit:
            break
        series = kline_series(r.get("id"))
        if not series:
            continue
        d7 = _close_on_series(series, r.get("检查日") or "")
        if d7 is None:
            continue
        try:
            ask = float(r.get("挂价") or 0)
            cost = float(r.get("成本") or 0)
        except Exception:
            continue
        if ask <= 0 or cost <= 0:
            continue
        hold = d7 >= ask - 1e-9
        realized = min(ask, d7) * SELL_NET_RATE
        r["7日后价"] = f"{d7:.2f}"
        r["7日后实得"] = f"{realized:.2f}"
        r["收益率"] = f"{(realized / cost - 1) * 100:+.1f}%"
        r["守价"] = "是" if hold else "否"
        r["状态"] = "已回查"
        r["回查日"] = today
        changed += 1
    if changed:
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=NEAR_TRACK_HEADER, extrasaction="ignore")
                w.writeheader()
                for r in rows:
                    w.writerow(r)
        except Exception as ex:
            log(f"近失跟踪回写失败：{ex}")
            return 0
        log(f"近失跟踪回查完成 {changed} 条")
    try:
        with open(stub, "w", encoding="utf-8") as f:
            f.write(today)
    except Exception:
        pass
    try:
        near_track_summary(cfg)
    except Exception as ex:
        log(f"近失汇总出错：{type(ex).__name__} {ex}")
    return changed

def _pct_num(s):
    try:
        return float((s or "").replace("%", "").replace("+", "").strip())
    except Exception:
        return None

def _near_raw_stats(d, days=14):
    """统计原始近失流水（近失_日期.csv，每次扫描都写）里每个 id 的出现次数。
    这份流水不做按标的合并；它和近失跟踪台账是两回事。"""
    out = {}
    if not d:
        return out
    cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    try:
        names = os.listdir(d)
    except Exception:
        return out
    for name in names:
        if not name.startswith("近失_") or not name.endswith(".csv"):
            continue
        date = name[3:-4]
        if len(date) != 10 or date < cutoff:
            continue
        for r in _rows_of(os.path.join(d, name)):
            rid = (r.get("链接") or "").rstrip("/").split("/")[-1]
            if not rid:
                continue
            s = out.setdefault(rid, {"n": 0, "days": set(), "name": "", "platform": "",
                                     "game": "", "scores": [],
                                     "grades": {k: 0 for k in "SABCD"}, "gates": {}, "last": ""})
            s["n"] += 1
            s["days"].add(date)
            s["name"] = r.get("名称") or s["name"]
            s["platform"] = r.get("平台") or s["platform"]
            s["game"] = r.get("游戏") or s["game"]
            try:
                s["scores"].append(float(r.get("评分") or 0))
            except Exception:
                pass
            gr = r.get("等级") or ""
            if gr in s["grades"]:
                s["grades"][gr] += 1
            for gate in (r.get("卡在哪") or "").split("；"):
                gate = gate.strip()
                if gate:
                    s["gates"][gate] = s["gates"].get(gate, 0) + 1
            ts = r.get("时间") or ""
            if ts > s["last"]:
                s["last"] = ts
    return out

def near_track_summary(cfg):
    """按 id 汇总：跟踪次数（每批一行）+ 原始出现次数（每次扫描一行），
    再加首末日期、等级/评分、卡点、守价率。重复出现不是错误，单独统计，
    用来判断“频繁被拦”的标的是不是被误杀。"""
    nm = cfg.get("near_miss") or {}
    if not nm.get("track_enabled", True):
        return 0
    path = near_track_path(cfg)
    if not path or not os.path.exists(path):
        return 0
    rows = _rows_of(path)
    groups = {}
    for r in rows:
        rid = r.get("id") or ""
        if rid:
            groups.setdefault(rid, []).append(r)
    raw = _near_raw_stats(os.path.dirname(path))
    ids = list(groups.keys()) + [rid for rid in raw if rid not in groups]
    if not ids:
        return 0
    out = []
    for rid in ids:
        g = sorted(groups.get(rid, []), key=lambda r: (r.get("记录日") or "", r.get("批次") or ""))
        rs = raw.get(rid)
        last = g[-1] if g else None
        scores, grades, gates = [], {k: 0 for k in "SABCD"}, {}
        if rs:
            scores, grades, gates = rs["scores"], rs["grades"], rs["gates"]
        else:
            for r in g:
                try:
                    scores.append(float(r.get("评分") or 0))
                except Exception:
                    pass
                gr = r.get("等级") or ""
                if gr in grades:
                    grades[gr] += 1
                for gate in (r.get("卡在哪") or "").split("；"):
                    gate = gate.strip()
                    if gate:
                        gates[gate] = gates.get(gate, 0) + 1
        done, rets, holds = [], [], 0
        for r in g:
            if (r.get("状态") or "") == "已回查" and (r.get("守价") or "") in ("是", "否"):
                done.append(r)
                if r.get("守价") == "是":
                    holds += 1
                v = _pct_num(r.get("收益率"))
                if v is not None:
                    rets.append(v)
        dates = [r.get("记录日") or "" for r in g] + (sorted(rs["days"]) if rs else [])
        dates = [x for x in dates if x]
        lane_hi = sum(1 for r in g if (r.get("选取") or "") == "高频")
        lane_sc = sum(1 for r in g if (r.get("选取") or "评分") == "评分")
        top_gate = sorted(gates.items(), key=lambda kv: (-kv[1], kv[0]))[:2]
        out.append({
            "id": rid,
            "名称": (last.get("名称", "") if last else "") or (rs["name"] if rs else ""),
            "平台": (last.get("平台", "") if last else "") or (rs["platform"] if rs else ""),
            "游戏": (last.get("游戏", "") if last else "") or (rs["game"] if rs else ""),
            "跟踪次数": len(g),
            "高频跟踪次数": lane_hi,
            "评分跟踪次数": lane_sc,
            "原始出现次数": rs["n"] if rs else len(g),
            "原始出现天数": len(rs["days"]) if rs else (1 if g else 0),
            "首次记录日": min(dates) if dates else "",
            "最近记录日": max(dates) if dates else "",
            "平均评分": f"{sum(scores) / len(scores):.0f}" if scores else "",
            "最高评分": f"{max(scores):.0f}" if scores else "",
            "S": grades["S"], "A": grades["A"], "B": grades["B"],
            "C": grades["C"], "D": grades["D"],
            "已回查": len(done), "守价次数": holds,
            "守价率": f"{holds / len(done) * 100:.0f}%" if done else "",
            "平均收益率": f"{sum(rets) / len(rets):+.1f}%" if rets else "",
            "主要卡点": "；".join(f"{k}×{v}" for k, v in top_gate),
        })
    out.sort(key=lambda x: (-int(x["原始出现次数"]), -int(x["跟踪次数"]),
                            x["最近记录日"], x["名称"]))
    header = ["id", "名称", "平台", "游戏", "跟踪次数", "高频跟踪次数", "评分跟踪次数",
              "原始出现次数", "原始出现天数",
              "首次记录日", "最近记录日", "平均评分", "最高评分", "S", "A", "B", "C", "D",
              "已回查", "守价次数", "守价率", "平均收益率", "主要卡点"]
    p = os.path.join(os.path.dirname(path), "近失汇总.csv")
    try:
        with open(p, "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore")
            w.writeheader()
            w.writerows(out)
    except Exception as ex:
        log(f"近失汇总写入失败：{ex}")
        return 0
    return len(out)

# ---------------- 开机自检（2026-11-25 新增） ----------------
def _newest_snapshot_ts(d):
    """stub 读不到时，用最新快照文件的修改时间兜底"""
    try:
        fs = [os.path.join(d, f) for f in os.listdir(d)
              if f.startswith("快照_") and f.endswith(".csv")]
        return max(os.path.getmtime(p) for p in fs) if fs else 0
    except Exception:
        return 0

def _rows_of(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []

def _file_date(name):
    """快照_2026-11-25.csv → 2026-11-25"""
    try:
        return name[name.index("_") + 1:-4]
    except Exception:
        return ""

def boot_selfcheck(cfg=None, do_notify=True):
    """启动自检：断档多久、近 7 天攒了多少、回查结果如何。写 自检_日期.txt，返回摘要文本"""
    cfg = cfg or load_config()
    sc = cfg.get("selfcheck") or {}
    if not sc.get("on_boot", True):
        return ""
    d = snapshot_dir(cfg)
    if not d:
        return ""
    now = datetime.now()
    week0 = (now - timedelta(days=6)).strftime("%Y-%m-%d")
    interval = float((cfg.get("runtime") or {}).get("snapshot_interval_minutes", 60) or 60)

    last_ts = 0
    try:
        with open(os.path.join(d, ".last_snapshot"), encoding="utf-8") as f:
            last_ts = float((f.read() or "0").strip())
    except Exception:
        last_ts = 0
    if not last_ts:
        last_ts = _newest_snapshot_ts(d)

    snap_files = snap_rows = 0
    near_files = near_rows = 0
    try:
        names = os.listdir(d)
    except Exception:
        names = []
    for name in names:
        if not name.endswith(".csv") or "成交跟踪" in name or "近失跟踪" in name:
            continue
        fdate = _file_date(name)
        if not fdate or fdate < week0:
            continue
        p = os.path.join(d, name)
        n = len(_rows_of(p))
        if name.startswith("快照_"):
            snap_files += 1
            snap_rows += n
        elif name.startswith("近失_"):
            near_files += 1
            near_rows += n

    trk = _rows_of(os.path.join(d, "成交跟踪.csv"))
    rec = [r for r in trk if (r.get("记录日") or "") >= week0]
    sg = sum(1 for r in rec if r.get("等级") == "S")
    ag = sum(1 for r in rec if r.get("等级") == "A")
    done = [r for r in trk if (r.get("回查日") or "") >= week0
            and (r.get("状态") or "") == "已回查"]
    # 2026-12-06 修：只认真正的解冻日口径；缺列的老记录不再回退成“是否触及/旧收益率”
    done7 = [r for r in done if (r.get("解冻守价") or "") in ("是", "否")]
    hit = sum(1 for r in done7 if r.get("解冻守价") == "是")
    rets = []
    for r in done7:
        v = (r.get("解冻日收益率") or "").replace("%", "").replace("+", "").strip()
        try:
            rets.append(float(v))
        except Exception:
            pass
    avg = (sum(rets) / len(rets)) if rets else None

    ntrk = _rows_of(os.path.join(d, "近失跟踪.csv"))
    nrec = [r for r in ntrk if (r.get("记录日") or "") >= week0]
    ndone = [r for r in ntrk if (r.get("回查日") or "") >= week0
             and (r.get("状态") or "") == "已回查"]
    nrets = []
    for r in ndone:
        v = (r.get("收益率") or "").replace("%", "").replace("+", "").strip()
        try:
            nrets.append(float(v))
        except Exception:
            pass
    navg = (sum(nrets) / len(nrets)) if nrets else None

    if last_ts:
        gap_h = max(0.0, (now.timestamp() - last_ts) / 3600.0)
        last_s = datetime.fromtimestamp(last_ts).strftime("%Y-%m-%d %H:%M")
        missed = max(0, int(gap_h * 60 / interval) - 1) if interval > 0 else 0
    else:
        gap_h, last_s, missed = None, "无", 0

    gap_txt = "断档：还没有任何快照（本机首次运行）" if gap_h is None else (
        f"断档：上次快照 {last_s}，距今 {gap_h:.1f} 小时" +
        (f"，约 {missed} 轮没采到" if missed > 0 else "（正常）"))
    line2 = (f"近7天：快照 {snap_files} 份/{snap_rows} 行，近失 {near_files} 份/{near_rows} 行；"
             f"S {sg} 条 · A {ag} 条")
    line3 = f"成交跟踪：近7天记 {len(rec)} 条，已回查 {len(done)} 条"
    if done7:
        rate = hit / len(done7) * 100
        line3 += f"，解冻日口径 {len(done7)} 条中守价 {hit} 条（{rate:.0f}%）"
        if avg is not None:
            line3 += f"，平均收益率（解冻日口径） {avg:+.1f}%"
        if len(done7) < 5:
            line3 += "（样本太少，先别当结论）"
    elif done:
        line3 += f"，解冻日口径暂无数据（旧口径 {len(done)} 条留档，不计入）"
    line4 = ""
    if nrec or ndone:
        nids = len({r.get("id") for r in nrec if r.get("id")})
        ndup = len(nrec) - nids
        line4 = (f"近失跟踪：近7天记 {len(nrec)} 条（唯一 id {nids}，重复 {ndup}），"
                 f"已回查 {len(ndone)} 条")
        if navg is not None:
            line4 += f"，假想平均收益率 {navg:+.1f}%"
    head = ("自检：断档 —" if gap_h is None else f"自检：断档 {gap_h:.1f}h") + \
           f"｜近7天 S {sg} · A {ag}" + \
           (f"｜回查 {len(done7)} 条守价 {hit}" if done7 else "｜暂无解冻日回查") + \
           (f"｜近失回查 {len(ndone)}" if ndone else "")
    lines = [f"{now:%Y-%m-%d %H:%M} 开机自检", gap_txt, line2, line3]
    if line4:
        lines.append(line4)
    lines.append("（本条已追加到本地自检记录，供每周巡检引用）")
    text = "\n".join(lines)
    try:
        with open(os.path.join(d, f"自检_{now:%Y-%m-%d}.txt"), "a", encoding="utf-8") as f:
            f.write(text + "\n\n")
    except Exception as ex:
        log(f"自检写入失败：{ex}")
    log(head)

    gap_warn = float(sc.get("notify_gap_hours", 6) or 0)
    if (do_notify and gap_h is not None and gap_warn > 0 and gap_h >= gap_warn
            and (cfg.get("runtime") or {}).get("notify", True)):
        try:
            notify(f"采样断档 {gap_h:.0f} 小时", f"{gap_txt}。漏掉的那几轮数据只在云端或两边都缺。")
        except Exception:
            pass
    return text

# ---------------- 主流程 ----------------
def daily_calendar_audit(cfg):
    """日历自检：每天最多一次，只写日志/报告，不打扰"""
    try:
        stub = os.path.join(HERE, ".calendar_audit")
        today_s = str(date.today())
        last = ""
        if os.path.exists(stub):
            with open(stub, "r", encoding="utf-8") as f:
                last = (f.read() or "").strip()
        if last == today_s:
            return
        issues = audit_calendar(cfg)
        msg = f"{len(issues)} 项待看（见 事件巡检 目录）" if issues else "通过"
        log(f"日历自检：{msg}")
        with open(stub, "w", encoding="utf-8") as f:
            f.write(today_s)
    except Exception:
        pass


def scan_once(cfg, do_notify=True):
    try:
        sync_steam_sales(cfg)
    except Exception:
        pass
    daily_calendar_audit(cfg)
    rows = fetch_all(cfg)
    log(f"取到 {len(rows)} 条符合站点筛选的候选")
    if not rows:
        return 0

    # 价差分档：站点按最宽档放行，这里按平台价再收紧一轮
    kept = []
    for row in rows:
        sell = row.get("steamSellPrice") or 0
        buy = row.get("steamBuyPrice") or 0
        price = row.get(f"{row.get('platform')}SellPrice") or 0
        if sell > 0 and buy > 0:
            sp = (sell - buy) / buy * 100
            cap = spread_cap(cfg, price)
            if sp > cap + 0.05:
                log("分档剔除·价差 %.1f%% > %g%%（平台价 ¥%.2f）%s [%s]"
                    % (sp, cap, price, row.get("cnName"), row.get("platform")))
                continue
        kept.append(row)
    if len(kept) != len(rows):
        log(f"价差分档剔除 {len(rows) - len(kept)} 条，保留 {len(kept)} 条")
    rows = kept
    if not rows:
        return 0

    graded = []
    for row in rows:
        e = evaluate(row, cfg)
        graded.append((row, e))
    graded.sort(key=lambda t: (GRADE_ORDER.get(t[1]["grade"], 9), -t[1]["score"], t[1]["ratio"]))

    record_samples(graded, cfg)

    print("\n=== 候选评级（A>B>C，D 为命中风险项） ===")
    for row, e in graded:
        print(fmt_row(row, e))
        for rk in e["risks"]:
            print(f"      └ 风险：{rk}")

    grades_alert = (cfg.get("rules") or {}).get("notify_only_grade") or ["S", "A"]
    hits = [(row, e) for row, e in graded if e["grade"] in grades_alert]
    if not hits:
        log("本轮没有 A/S 级标的")
        return 0

    state = load_state()
    now = time.time()
    fresh_hits = []
    for row, e in hits:
        key = f"{row['id']}-{row['platform']}"
        last = state.get(key, 0)
        if now - last < cfg["rules"]["dedupe_hours"] * 3600:
            continue
        fresh_hits.append((row, e))

    if fresh_hits:
        lines = []
        for row, e in fresh_hits[:4]:
            lines.append(f"[{e['grade']}] {row['cnName']} [{row['platform']}] r={e['ratio']:.4f} "
                         f"标的¥{e['sell']:.2f} 7日{e['p7']:+.1f}% 分{e['score']:.0f}")
        body = "；".join(lines)
        ns = sum(1 for _, e in fresh_hits if e["grade"] == "S")
        log(f"S/A 级 {len(fresh_hits)} 条（S {ns} 条）：{body}")
        pushed_ok = True
        if do_notify and cfg["runtime"].get("notify", True):
            pushed_ok = bool(notify(f"挂刀机会 {len(fresh_hits)} 条（S {ns}）", body))
        if pushed_ok:
            # 推送成功（或本机通知已弹出 / 不要求通知）才记入去重并落 alerts.csv；
            # 通知失败不记状态，下一轮同标的还会重试，避免通道抖动把 S 级吞 12 小时。
            for row, e in fresh_hits:
                state[f"{row['id']}-{row['platform']}"] = now
            save_state(state)
            write_alert_csv(fresh_hits)
        else:
            log("推送失败：本轮标的未记入去重，下一轮会重试")
    else:
        log(f"A/S 级 {len(hits)} 条，但都在去重窗口内，不重复提醒")
    return len(fresh_hits)

def main():
    cfg = load_config()
    args = sys.argv[1:]
    mode = "--once"
    for a in args:
        if a in ("--loop", "--once", "--test", "--selfcheck"):
            mode = a

    if mode == "--test":
        notify("挂刀监控测试", "如果你看到这条通知，说明提醒通道正常")
        print("已发送测试通知，请查看屏幕右下角")
        return

    if mode == "--selfcheck":
        print(boot_selfcheck(cfg, do_notify=False), flush=True)
        return

    if mode == "--once":
        try:
            scan_once(cfg)
        except UpstreamError as ex:
            # 临时上游故障：退出码 0、不写 .last_sample、不产出半截快照；
            # 下一跳（5 分钟后）gate 仍判定到点，会自动重试。真正的代码错误仍会抛异常标红。
            log(f"上游接口异常，本轮未采样（不记采样时间，下一轮自动重试）：{ex}")
            gh_output("ok", "false")
            return
        gh_output("ok", "true")
        return

    log(f"开始轮询，间隔 {cfg['runtime']['interval_seconds']} 秒，Ctrl+C 停止")
    while True:
        try:
            scan_once(cfg)
        except Exception as ex:
            log(f"本轮出错：{type(ex).__name__} {ex}")
        time.sleep(cfg["runtime"]["interval_seconds"])

if __name__ == "__main__":
    main()
