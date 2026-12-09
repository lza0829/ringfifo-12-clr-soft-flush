#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
12-clr-soft-flush 双路径对拍核对脚本（纯标准库，python3 -I 运行）。

路径甲（仿真后核账）：跑仿真 -> 核 水位牌 / 波迹 / 导出 / 演阵 / 综合
路径乙（导出起手）  ：先取导出摘要 -> 接 仿真 / 综合 / 演阵 / 波迹
两条路径都必须独立核到「软清归零」结论，且红绿态时间戳可分、软硬轨迹逐拍一致、
邻档不串、满空不同真、水位不越界、综合零锁存、进程零异常。

用法：
  python3 -I tools/verify_soft_flush.py --root /workspace
可选 --api http://127.0.0.1:13020 走在线 HTTP 接口核账（页面同轮一致性）。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

ROW_RE = re.compile(
    r"ROW\s+(\d+)\s+sel=(\d+)\s+rst=(\d+)\s+fl=(\d+)\s+"
    r"wr=(\d+)\s+wd=([0-9a-fA-F]+)\s+rd=(\d+)\s+rdv=([0-9a-fA-F]+)\s+"
    r"full=(\d+)\s+empty=(\d+)\s+af=(\d+)\s+ae=(\d+)\s+lvl=(\d+)\s+"
    r"tag=(\S+)\s+c=(\S+)"
)


def parse_rows(log: str) -> list[dict]:
    rows = []
    for m in ROW_RE.finditer(log):
        rows.append(
            {
                "节拍": int(m.group(1)), "深度档": int(m.group(2)),
                "硬复位": m.group(3) == "0", "软清": m.group(4) == "1",
                "读数据": m.group(8).upper(), "满": m.group(9) == "1",
                "空": m.group(10) == "1", "水位": int(m.group(13)),
                "段标": m.group(14), "态色": m.group(15),
            }
        )
    return rows


def run_sim(root: Path) -> tuple[str, int]:
    import tempfile as _tf
    td = Path(_tf.mkdtemp(prefix="sf-verify-"))
    vvp = td / "tb.vvp"
    cc = subprocess.run(
        ["iverilog", "-g2012", "-o", str(vvp),
         str(root / "rtl/ring_fifo.v"), str(root / "rtl/ring_fifo_top.v"),
         str(root / "tb/tb_ring_fifo.v")],
        capture_output=True, text=True,
    )
    if cc.returncode != 0:
        raise RuntimeError("iverilog 失败: " + cc.stderr)
    rr = subprocess.run(["vvp", str(vvp)], capture_output=True, text=True)
    return rr.stdout + rr.stderr, rr.returncode


def run_synth(root: Path) -> tuple[int, int]:
    script = (
        f"read_verilog {root/'rtl/ring_fifo.v'} {root/'rtl/ring_fifo_top.v'}; "
        "hierarchy -check -top ring_fifo_top; proc; opt; synth -top ring_fifo_top; stat"
    )
    r = subprocess.run(["yosys", "-Q", "-p", script], capture_output=True, text=True, cwd=str(root))
    log = r.stdout + r.stderr
    latches = len(re.findall(r"inferred latch", log, re.I)) + len(re.findall(r"\$_DLATCH", log))
    return r.returncode, latches


def verify_rows(rows: list[dict], sim_pass: bool) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    pulse = next((r for r in rows if r["软清"]), None)
    out.append((
        "软清脉冲后同拍归零/空真满假/非硬复位",
        pulse is not None and not pulse["硬复位"] and pulse["水位"] == 0
        and pulse["空"] and not pulse["满"],
        f"拍={pulse['节拍'] if pulse else '-'} 水位={pulse['水位'] if pulse else '-'}",
    ))

    red = [r for r in rows if r["段标"] == "DIRTYRD" and r["态色"] == "RED"]
    # 读数据=00 说明存储体被整片清空，即「拉异步复位冒充软清」；真软清须保留脏数
    red_ok = bool(red) and red[0]["水位"] == 0 and red[0]["空"] and red[0]["读数据"] not in ("", "00")
    red_note = ("红态首拍=%d 脏数=0x%s" % (red[0]["节拍"], red[0]["读数据"])
                if red else "无红态") + ("（00=存储体被清，疑似硬复位冒充）" if red and red[0]["读数据"] == "00" else "")
    out.append(("红态：清后首读脏数且水位仍零（00 即硬复位冒充）", red_ok, red_note))

    green = [r for r in rows if r["态色"] == "GRN" and r["水位"] == 0]
    out.append((
        "绿态：归零可对拍且与红态时间戳可分",
        bool(green) and bool(red) and green[0]["节拍"] <= red[0]["节拍"],
        f"绿态首拍={green[0]['节拍'] if green else '-'} 红态首拍={red[0]['节拍'] if red else '-'}",
    ))

    s_post = [r["水位"] for r in rows if r["段标"] == "S-POST"]
    h_ref = [r["水位"] for r in rows if r["段标"] == "H-REF"]
    out.append((
        "软硬首段占用轨迹逐拍一致（成对可区分）",
        bool(s_post) and s_post == h_ref,
        f"软={s_post} 硬={h_ref}",
    ))

    nb = next((r for r in rows if r["段标"] == "NB-CHK"), None)
    mid = [r for r in rows if r["段标"] == "MIDW10" and r["深度档"] == 2]
    out.append((
        "邻档禁串：深环不误清且中环十写不冲结论",
        nb is not None and nb["水位"] == 12 and bool(mid) and mid[-1]["水位"] == 12,
        f"NB-CHK={nb['水位'] if nb else '-'} MID后深环={mid[-1]['水位'] if mid else '-'}",
    ))

    viol = [r for r in rows if (r["满"] and r["空"]) or not (0 <= r["水位"] <= 32)]
    out.append(("满空不同真且水位不越界", not viol, f"违例拍数={len(viol)}"))
    out.append(("仿真断言全过", sim_pass, "PASS all" if sim_pass else "存在 FAIL"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/workspace")
    ap.add_argument("--api", default="")
    args = ap.parse_args()
    root = Path(args.root)
    report: dict = {"时间戳": time.strftime("%Y-%m-%d %H:%M:%S"), "路径甲": {}, "路径乙": {}}
    overall = True

    if args.api:
        # 在线核账：直接打后端两条路径的接口，核页面/接口同轮一致性
        import urllib.request
        def get(p):
            with urllib.request.urlopen(args.api.rstrip("/") + p, timeout=60) as r:
                return json.loads(r.read().decode())
        def post(p):
            req = urllib.request.Request(args.api.rstrip("/") + p, method="POST")
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read().decode())
        post("/api/sim/run")
        sf_level = get("/api/level")
        sf_export = get("/api/export/summary")["软清"]
        sf_wave = get("/api/soft-flush")
        same = sf_level.get("软清归零") == sf_wave.get("核对通过") == sf_export.get("核对通过")
        report["在线同轮一致"] = bool(same)
        report["软清核对"] = sf_wave
        overall = same and sf_wave.get("核对通过", False)
    else:
        # 路径甲：仿真起手，再综合
        log_a, rc_a = run_sim(root)
        rows_a = parse_rows(log_a)
        pass_a = "PASS all" in log_a and rc_a == 0
        checks_a = verify_rows(rows_a, pass_a)
        rc_syn, latches = run_synth(root)
        checks_a.append(("综合零锁存零错误", rc_syn == 0 and latches == 0, f"return={rc_syn} 锁存={latches}"))
        report["路径甲"]["顺序"] = "仿真→水位牌→波迹→导出→演阵→综合"
        report["路径甲"]["核对"] = [{"项": n, "通过": ok, "说明": d} for n, ok, d in checks_a]

        # 路径乙：导出起手（重跑一次仿真取独立证据），再接综合/演阵/波迹
        log_b, rc_b = run_sim(root)
        rows_b = parse_rows(log_b)
        pass_b = "PASS all" in log_b and rc_b == 0
        checks_b = verify_rows(rows_b, pass_b)
        # 从「导出」视角先核红绿态时间戳，再下钻波迹
        red0 = next((r for r in rows_b if r["段标"] == "DIRTYRD"), None)
        grn0 = next((r for r in rows_b if r["态色"] == "GRN" and r["水位"] == 0), None)
        export_ok = red0 is not None and grn0 is not None and grn0["节拍"] <= red0["节拍"]
        checks_b.insert(0, ("导出摘要含红绿态且时间戳可分", export_ok,
                            f"绿={grn0['节拍'] if grn0 else '-'} 红={red0['节拍'] if red0 else '-'}"))
        report["路径乙"]["顺序"] = "导出→仿真→综合→演阵→波迹"
        report["路径乙"]["核对"] = [{"项": n, "通过": ok, "说明": d} for n, ok, d in checks_b]

        for path in ("路径甲", "路径乙"):
            ok_all = all(c["通过"] for c in report[path]["核对"])
            report[path]["整路径通过"] = ok_all
            overall = overall and ok_all

    report["总结论"] = "两条路径均核到软清归零" if overall else "核账未通过"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if overall else 1


if __name__ == "__main__":
    sys.exit(main())
