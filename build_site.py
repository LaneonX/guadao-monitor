#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 data/ 里的最新快照渲染成静态手机看板 docs/index.html（GitHub Pages 用，只读）。
数据全部在构建时内嵌，页面不依赖任何外部请求，打开既是最新一次采样的结果。
"""
import csv
import glob
import json
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
OUT = os.path.join(HERE, "docs")
CST = ZoneInfo("Asia/Shanghai")


def _read_csv(path):
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as f:
            return list(csv.DictReader(f))
    except Exception:
        return []


def _newest(prefix):
    files = sorted(glob.glob(os.path.join(DATA, prefix + "_*.csv")))
    return files[-1] if files else None


def _latest_ts(rows):
    ts = ""
    for r in rows:
        t = (r.get("时间") or "").strip()
        if t > ts:
            ts = t
    return ts


def build_state():
    snap = _newest("快照")
    near = _newest("近失")
    funnel = _newest("漏斗")
    rows = _read_csv(snap) if snap else []

    # 同一天的文件是多轮追加的：页面只看最新一轮（同一时间戳）的样本
    last_ts = _latest_ts(rows)
    if last_ts:
        rows = [r for r in rows if (r.get("时间") or "").strip() == last_ts]

    keep = [r for r in rows if r.get("等级") in ("S", "A")]
    keep.sort(key=lambda r: (0 if r.get("等级") == "S" else 1, -(float(r.get("评分") or 0))))
    grade_count = {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0}
    for r in rows:
        g = r.get("等级")
        if g in grade_count:
            grade_count[g] += 1

    near_rows = _read_csv(near) if near else []
    near_last = _latest_ts(near_rows)
    if near_last:
        near_rows = [r for r in near_rows if (r.get("时间") or "").strip() == near_last]
    why = {}
    for r in near_rows:
        for k in ("比例", "日成交", "7日", "价差", "价格"):
            if k in (r.get("卡在哪") or ""):
                why[k] = why.get(k, 0) + 1

    frows = _read_csv(funnel) if funnel else []
    fun = {}
    for k in ("取回行数", "比例出界", "日成交不足", "7日出界"):
        total = 0
        for r in frows:
            try:
                total += int(r.get(k) or 0)
            except Exception:
                pass
        fun[k] = total

    track = _read_csv(os.path.join(DATA, "成交跟踪.csv"))
    done = [t for t in track if (t.get("状态") or "").find("已回查") >= 0]
    hit = [t for t in done if (t.get("是否触及") or "").strip() in ("是", "1", "True", "true")]
    rets = []
    for t in done:
        v = (t.get("收益率") or "").replace("%", "").strip()
        try:
            rets.append(float(v))
        except Exception:
            pass

    now = datetime.now(CST)
    age_min = None
    if last_ts:
        try:
            t = datetime.strptime(last_ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=CST)
            age_min = round((now - t).total_seconds() / 60)
        except Exception:
            age_min = None

    return {
        "snapshot_file": os.path.basename(snap) if snap else "",
        "snapshot_time": last_ts or "—",
        "age_min": age_min,
        "rows_total": len(rows),
        "grade_count": grade_count,
        "list": keep,
        "near": {
            "file_time": near_last or "—",
            "count": len(near_rows),
            "why": why,
        },
        "funnel": {"rounds": len(frows), **fun},
        "track": {
            "total": len(track),
            "done": len(done),
            "hit": len(hit),
            "hit_rate": round(len(hit) / len(done) * 100, 1) if done else None,
            "avg_ret": round(sum(rets) / len(rets), 1) if rets else None,
        },
        "now": now.strftime("%m-%d %H:%M:%S"),
    }


PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow">
<title>挂刀助手 · 云端看板</title>
<style>
:root{--bg:#0f1216;--card:#191f27;--line:#2a3341;--txt:#e6edf6;--dim:#8b9bb0;
--s:#22c55e;--a:#3b82f6;--b:#eab308;--c:#94a3b8;--d:#ef4444;--warn:#f59e0b}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif;padding:14px 14px 40px}
h1{font-size:17px;margin:0 0 2px;font-weight:600}
.sub{color:var(--dim);font-size:12px;margin-bottom:12px}
.bar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:12px}
.dot{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:5px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:14px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:9px 10px}
.stat .k{color:var(--dim);font-size:11px}
.stat .v{font-size:19px;font-weight:600;margin-top:2px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px;margin-bottom:10px}
.top{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.badge{font-size:12px;font-weight:700;padding:2px 8px;border-radius:6px;color:#08120c}
.badge.S{background:var(--s)}.badge.A{background:var(--a);color:#04101f}
.name{font-weight:600;font-size:15px;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.score{color:var(--dim);font-size:12px}
.grid{display:grid;grid-template-columns:repeat(3,1fr);gap:6px 8px;margin:8px 0 6px}
.cell .k{color:var(--dim);font-size:11px}
.cell .v{font-size:14px;font-weight:500}
.risk{color:var(--warn);font-size:12px;margin-top:2px}
.muted{color:var(--dim);font-size:12px}
.section{margin-top:18px}
.section h2{font-size:13px;color:var(--dim);font-weight:500;margin:0 0 8px}
pre{white-space:pre-wrap;font-size:12px;color:var(--dim);margin:0}
a{color:#7dd3fc;text-decoration:none}
</style></head>
<body>
<h1>挂刀助手 · 云端看板</h1>
<div class="sub" id="sub">加载中…</div>
<div class="bar"><span id="stale"></span><span class="muted">· 每 15 分钟自动采样（GitHub Actions）</span></div>

<div class="stats">
<div class="stat"><div class="k">S 级</div><div class="v" id="nS">-</div></div>
<div class="stat"><div class="k">A 级</div><div class="v" id="nA">-</div></div>
<div class="stat"><div class="k">本轮候选</div><div class="v" id="nAll">-</div></div>
</div>

<div id="list"></div>

<div class="section"><h2>近失与漏斗（最新一轮样本）</h2><pre id="extra"></pre></div>
<div class="section"><h2>成交跟踪（7 天回查）</h2><pre id="track"></pre></div>

<script>
const D=__STATE_JSON__;
(function(){
  document.getElementById('sub').textContent=`数据时间 ${D.snapshot_time} · 共 ${D.rows_total} 条 · 页面生成于 ${D.now}`;
  let age=null;
  if(D.snapshot_time && D.snapshot_time!=='—'){
    const t=Date.parse(D.snapshot_time.replace(' ','T')+'+08:00');
    if(!isNaN(t)) age=Math.round((Date.now()-t)/60000);
  }
  const stale=document.getElementById('stale');
  if(age===null){stale.innerHTML='<span class="dot" style="background:#ef4444"></span>没有数据文件';}
  else if(age<=30){stale.innerHTML=`<span class="dot" style="background:#22c55e"></span>数据新鲜（${age} 分钟前）`;}
  else if(age<=90){stale.innerHTML=`<span class="dot" style="background:#f59e0b"></span>稍旧（${age} 分钟前）`;}
  else {stale.innerHTML=`<span class="dot" style="background:#ef4444"></span>已停更 ${Math.round(age/60)} 小时`;}
  document.getElementById('nS').textContent=D.grade_count.S;
  document.getElementById('nA').textContent=D.grade_count.A;
  document.getElementById('nAll').textContent=D.rows_total;
  const list=document.getElementById('list');
  if(!D.list.length){list.innerHTML='<div class="card muted">本轮没有 S / A 级标的。向下看近失样本，能知道被哪道闸挡的。</div>';}
  else{list.innerHTML=D.list.map(x=>`
  <div class="card">
    <div class="top"><span class="badge ${x['等级']}">${x['等级']}</span>
      <span class="name">${x['名称']}</span><span class="score">${x['评分']} 分</span></div>
    <div class="muted">${x['平台']} · ${x['品类']} · 比例 ${x['挂刀比例']} · 价差 ${x['价差%']}%</div>
    <div class="grid">
      <div class="cell"><div class="k">Steam 售价</div><div class="v">¥${x['Steam售价']}</div></div>
      <div class="cell"><div class="k">求购</div><div class="v">¥${x['Steam求购']}</div></div>
      <div class="cell"><div class="k">日成交</div><div class="v">${x['日成交']}</div></div>
      <div class="cell"><div class="k">1 日</div><div class="v">${x['1日']}</div></div>
      <div class="cell"><div class="k">3 日</div><div class="v">${x['3日']}</div></div>
      <div class="cell"><div class="k">7 日</div><div class="v">${x['7日']}</div></div>
      <div class="cell"><div class="k">在售</div><div class="v">${x['在售']}</div></div>
      <div class="cell"><div class="k">库存天</div><div class="v">${x['库存天']}</div></div>
      <div class="cell"><div class="k">采样</div><div class="v">${x['时间']||''}</div></div>
    </div>
    ${x['风险']?`<div class="risk">⚠ ${x['风险']}</div>`:''}
    ${x['提示']?`<div class="muted">${x['提示']}</div>`:''}
    ${x['链接']?`<div class="muted"><a href="${x['链接']}" target="_blank">打开标的页 ↗</a></div>`:''}
  </div>`).join('');}
  const why=Object.entries(D.near.why).map(([k,v])=>k+' '+v).join(' / ')||'无';
  document.getElementById('extra').textContent=
   `近失 ${D.near.count} 条（${D.near.file_time}）\n卡点：${why}\n`+
   `漏斗 ${D.funnel.rounds} 轮：取回 ${D.funnel['取回行数']}，比例出界 ${D.funnel['比例出界']}，日成交不足 ${D.funnel['日成交不足']}，7日出界 ${D.funnel['7日出界']}`;
  const t=D.track;
  document.getElementById('track').textContent=
   `记录 ${t.total} 条，已回查 ${t.done} 条，触及挂价 ${t.hit} 条`+
   (t.done?`\n触及率 ${t.hit_rate}% · 平均收益率 ${t.avg_ret}%`:'\n（7 天窗口未到，暂无回查结果）');
})();
</script></body></html>"""


def main():
    state = build_state()
    html = PAGE.replace("__STATE_JSON__", json.dumps(state, ensure_ascii=False).replace("</", "<\\/"))
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)
    # 方便外部（如周检脚本）直接取数
    with open(os.path.join(OUT, "state.json"), "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    print(f"docs/index.html 已生成：快照 {state['snapshot_time']}，候选 {state['rows_total']}，"
          f"S {state['grade_count']['S']} / A {state['grade_count']['A']}")


if __name__ == "__main__":
    main()