# -*- coding: utf-8 -*-
"""跑 iverilog 仿真与 yosys 综合；解析节拍表与锁存告警。"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .catalog import DRILLS, INSTANCES


@dataclass
class RunStats:
    sim_count: int = 0
    synth_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_sim_ms: float = 0.0
    last_synth_ms: float = 0.0
    history: list[dict[str, Any]] = field(default_factory=list)


class RingWorkspace:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.rtl = self.root / "rtl"
        self.tb = self.root / "tb"
        self.synth_dir = self.root / "synth"
        self.stats = RunStats()
        self._last_sim: dict[str, Any] | None = None
        self._last_synth: dict[str, Any] | None = None
        self._iverilog = shutil.which("iverilog")
        self._vvp = shutil.which("vvp")
        self._yosys = shutil.which("yosys")

    def catalog_view(self) -> dict[str, Any]:
        return {"实例": INSTANCES, "说明": "三套环深可供切换演阵与仿真。"}

    def tool_status(self) -> dict[str, Any]:
        return {
            "仿真器": bool(self._iverilog and self._vvp),
            "综合器": bool(self._yosys),
            "说明": "缺工具时门闩记为未过，须在容器内安装工具链。",
        }

    def _parse_rows(self, log: str) -> list[dict[str, Any]]:
        rows = []
        # 12-clr-soft-flush：ROW 行新增 rst/fl（软清脉冲）/tag（段标）/c（红绿态）
        pat = re.compile(
            r"ROW\s+(\d+)\s+sel=(\d+)\s+rst=(\d+)\s+fl=(\d+)\s+"
            r"wr=(\d+)\s+wd=([0-9a-fA-F]+)\s+rd=(\d+)\s+rdv=([0-9a-fA-F]+)\s+"
            r"full=(\d+)\s+empty=(\d+)\s+af=(\d+)\s+ae=(\d+)\s+lvl=(\d+)\s+"
            r"tag=(\S+)\s+c=(\S+)"
        )
        for m in pat.finditer(log):
            rows.append(
                {
                    "节拍": int(m.group(1)),
                    "深度档": int(m.group(2)),
                    "硬复位": "是" if m.group(3) == "0" else "否",
                    "软清脉冲": "是" if m.group(4) == "1" else "否",
                    "写使能": "是" if m.group(5) == "1" else "否",
                    "写数据": m.group(6).upper(),
                    "读使能": "是" if m.group(7) == "1" else "否",
                    "读数据": m.group(8).upper(),
                    "满": "是" if m.group(9) == "1" else "否",
                    "空": "是" if m.group(10) == "1" else "否",
                    "几乎满": "是" if m.group(11) == "1" else "否",
                    "几乎空": "是" if m.group(12) == "1" else "否",
                    "水位": int(m.group(13)),
                    "段标": m.group(14),
                    "态色": m.group(15),
                }
            )
        return rows

    def run_sim(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not (self._iverilog and self._vvp):
            self.stats.process_faults += 1
            self.stats.sim_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_sim_ms = ms
            out = {
                "通过": False,
                "失败条数": 1,
                "耗时毫秒": round(ms, 2),
                "节拍": [],
                "日志摘要": "未找到仿真器，无法跑波形对拍",
                "末态水位": None,
                "末态满": None,
                "末态空": None,
            }
            self._last_sim = out
            self.stats.history.append({"时间": time.strftime("%Y-%m-%d %H:%M:%S"), "动作": "仿真", "结果": "未过"})
            return out

        with tempfile.TemporaryDirectory(prefix="ringfifo-sim-") as td:
            out_vvp = Path(td) / "tb.vvp"
            cmd_c = [
                self._iverilog,
                "-g2012",
                "-o",
                str(out_vvp),
                str(self.rtl / "ring_fifo.v"),
                str(self.rtl / "ring_fifo_top.v"),
                str(self.tb / "tb_ring_fifo.v"),
            ]
            try:
                c = subprocess.run(cmd_c, capture_output=True, text=True, timeout=120)
                if c.returncode != 0:
                    raise RuntimeError((c.stdout or "") + (c.stderr or ""))
                r = subprocess.run([self._vvp, str(out_vvp)], capture_output=True, text=True, timeout=120)
                log = (r.stdout or "") + (r.stderr or "")
            except Exception as ex:  # noqa: BLE001
                self.stats.process_faults += 1
                ms = (time.perf_counter() - t0) * 1000
                self.stats.last_sim_ms = ms
                self.stats.sim_count += 1
                out = {
                    "通过": False,
                    "失败条数": 1,
                    "耗时毫秒": round(ms, 2),
                    "节拍": [],
                    "日志摘要": f"仿真异常: {ex}",
                    "末态水位": None,
                    "末态满": None,
                    "末态空": None,
                }
                self._last_sim = out
                return out

        rows = self._parse_rows(log)
        fail_n = 0
        if re.search(r"FAIL\s+count=(\d+)", log):
            fail_n = int(re.search(r"FAIL\s+count=(\d+)", log).group(1))
        elif "PASS all" not in log:
            fail_n = max(1, len(re.findall(r"^FAIL", log, re.M)))
        last = rows[-1] if rows else None
        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_sim_ms = ms
        self.stats.sim_count += 1
        out = {
            "通过": fail_n == 0 and bool(rows),
            "失败条数": fail_n,
            "耗时毫秒": round(ms, 2),
            "节拍": rows,
            "日志摘要": "仿真通过" if fail_n == 0 else f"仿真未过，失败 {fail_n} 条",
            "末态水位": last["水位"] if last else None,
            "末态满": last["满"] if last else None,
            "末态空": last["空"] if last else None,
        }
        self._last_sim = out
        self.stats.history.append(
            {
                "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                "动作": "仿真",
                "耗时毫秒": round(ms, 2),
                "结果": "通过" if out["通过"] else "未过",
            }
        )
        return out

    def run_synth(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        if not self._yosys:
            self.stats.process_faults += 1
            self.stats.synth_count += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            out = {
                "通过": False,
                "锁存告警": 1,
                "耗时毫秒": round(ms, 2),
                "说明": "未找到综合器，无法检查锁存",
            }
            self._last_synth = out
            return out

        script = f"""
read_verilog {self.rtl / 'ring_fifo.v'} {self.rtl / 'ring_fifo_top.v'}
hierarchy -check -top ring_fifo_top
proc; opt
# 故意用 always 里的组合倾向检查：统计 dlatch 类单元
synth -top ring_fifo_top
stat
"""
        try:
            r = subprocess.run(
                [self._yosys, "-Q", "-p", script],
                capture_output=True,
                text=True,
                timeout=180,
                cwd=str(self.root),
            )
            log = (r.stdout or "") + (r.stderr or "")
        except Exception as ex:  # noqa: BLE001
            self.stats.process_faults += 1
            ms = (time.perf_counter() - t0) * 1000
            self.stats.last_synth_ms = ms
            self.stats.synth_count += 1
            out = {"通过": False, "锁存告警": 1, "耗时毫秒": round(ms, 2), "说明": f"综合异常: {ex}"}
            self._last_synth = out
            return out

        # 只认推断锁存与 $_DLATCH 单元；避免把日志里普通英文误计
        latch_hits = len(re.findall(r"inferred latch", log, re.I))
        latch_hits += len(re.findall(r"\$_DLATCH", log))
        ms = (time.perf_counter() - t0) * 1000
        self.stats.last_synth_ms = ms
        self.stats.synth_count += 1
        ok = r.returncode == 0 and latch_hits == 0
        out = {
            "通过": ok,
            "锁存告警": latch_hits,
            "耗时毫秒": round(ms, 2),
            "说明": "综合无锁存告警" if ok else f"综合未过或出现锁存告警 {latch_hits}",
        }
        self._last_synth = out
        self.stats.history.append(
            {
                "时间": time.strftime("%Y-%m-%d %H:%M:%S"),
                "动作": "综合",
                "耗时毫秒": round(ms, 2),
                "结果": "通过" if ok else "未过",
            }
        )
        return out

    def level_view(self) -> dict[str, Any]:
        sim = self._last_sim or self.run_sim()
        # 接口软清结果与页面水位牌共用同一份仿真，同轮一致
        sf = self.soft_flush_view()
        pulse = next((r for r in (sim.get("节拍") or []) if r.get("软清脉冲") == "是"), None)
        return {
            "水位": sim.get("末态水位"),
            "满": sim.get("末态满"),
            "空": sim.get("末态空"),
            "说明": "取最近一次仿真末态；未跑过则先自动仿真。",
            "仿真通过": sim.get("通过"),
            "软清归零": sf["核对通过"],
            "软清脉冲拍": sf["软清脉冲拍"],
            "软清拍水位": pulse["水位"] if pulse else None,
            "软清拍空": pulse["空"] if pulse else None,
            "软清拍满": pulse["满"] if pulse else None,
            "红态首拍": sf["红态首拍"],
            "绿态首拍": sf["绿态首拍"],
        }

    def wave_view(self) -> dict[str, Any]:
        sim = self._last_sim or self.run_sim()
        return {"节拍": sim.get("节拍") or [], "摘要": sim.get("日志摘要"), "通过": sim.get("通过")}

    def soft_flush_view(self) -> dict[str, Any]:
        """从仿真节拍表独立核软清结论：水位牌/波迹/导出/演阵四者同拍可核。"""
        sim = self._last_sim or self.run_sim()
        rows = sim.get("节拍") or []

        def chk(name: str, ok: bool, detail: str) -> dict[str, Any]:
            return {"项": name, "通过": bool(ok), "说明": detail}

        checks: list[dict[str, Any]] = []

        # 1) 软清脉冲拍：fl=1 且 rst 仍高（证明不是拉整片异步复位冒充）；同拍水位归零、空真满假
        pulse = next((r for r in rows if r.get("软清脉冲") == "是"), None)
        if pulse is None:
            checks.append(chk("软清脉冲", False, "未见软清脉冲拍"))
        else:
            checks.append(
                chk(
                    "软清脉冲",
                    pulse["硬复位"] == "否" and pulse["水位"] == 0
                    and pulse["空"] == "是" and pulse["满"] == "否",
                    f"节拍{pulse['节拍']} 软清且硬复位={pulse['硬复位']} 水位={pulse['水位']} 空={pulse['空']} 满={pulse['满']}",
                )
            )

        # 2) 红态：DIRTYRD 段首读仍脏，但水位零、空真（清与脏并存）
        red = [r for r in rows if r.get("段标") == "DIRTYRD" and r.get("态色") == "RED"]
        if not red:
            checks.append(chk("清后首读脏数(红态)", False, "未见红态导出"))
        else:
            r0 = red[0]
            ok = r0["水位"] == 0 and r0["空"] == "是" and r0["读数据"] not in ("00", "")
            checks.append(
                chk("清后首读脏数(红态)", ok,
                    f"节拍{r0['节拍']} 首读读数据=0x{r0['读数据']}（脏）水位={r0['水位']} 空={r0['空']}")
            )

        # 3) 绿态：软清后归零可对拍（SFLUSH 段存在水位零的绿态行），时间戳与红态可分
        green = [r for r in rows if r.get("态色") == "GRN" and r.get("水位") == 0]
        checks.append(
            chk("归零可对拍(绿态)", bool(green),
                f"绿态归零 {len(green)} 拍，首拍节拍{green[0]['节拍']}" if green else "未见绿态归零")
        )
        if pulse is not None and red:
            checks.append(
                chk("红绿时间戳可分", pulse["节拍"] <= red[0]["节拍"],
                    f"绿态脉冲节拍{pulse['节拍']} ≤ 红态首拍{red[0]['节拍']}")
            )

        # 4) 软硬轨迹对拍：S-POST 与 H-REF 两段水位序列逐拍一致且成对可区分
        s_post = [r["水位"] for r in rows if r.get("段标") == "S-POST"]
        h_ref = [r["水位"] for r in rows if r.get("段标") == "H-REF"]
        traj_ok = bool(s_post) and s_post == h_ref
        checks.append(
            chk("软硬轨迹对拍", traj_ok,
                f"软清段{len(s_post)}拍 vs 硬复位段{len(h_ref)}拍，逐拍{'一致' if traj_ok else '不一致'}")
        )

        # 5) 邻档禁串：NB-CHK 深环(sel=2)仍守 12；MIDW10 后深环仍 12
        nb = next((r for r in rows if r.get("段标") == "NB-CHK"), None)
        nb_ok = nb is not None and nb["深度档"] == 2 and nb["水位"] == 12
        mid = [r for r in rows if r.get("段标") == "MIDW10" and r["深度档"] == 2]
        mid_ok = bool(mid) and mid[-1]["水位"] == 12
        checks.append(chk("邻档禁串-深环不误清", nb_ok,
                          f"软清浅环后深环水位={nb['水位'] if nb else '缺'}" if nb else "未见邻档复查"))
        checks.append(chk("邻档禁串-中环十写不冲结论", mid_ok,
                          f"中环十写后深环水位={mid[-1]['水位'] if mid else '缺'}" if mid else "未见中环段"))

        # 6) 全程不变量：满空不同真、水位不越界（0..32）
        viol = [r for r in rows if (r["满"] == "是" and r["空"] == "是") or r["水位"] < 0 or r["水位"] > 32]
        checks.append(chk("满空不同真/水位不越界", not viol,
                          "全程无违例" if not viol else f"违例 {len(viol)} 拍"))

        all_ok = all(c["通过"] for c in checks) and bool(sim.get("通过"))
        return {
            "核对通过": all_ok,
            "仿真通过": bool(sim.get("通过")),
            "失败条数": sim.get("失败条数"),
            "红态首拍": red[0]["节拍"] if red else None,
            "绿态首拍": green[0]["节拍"] if green else None,
            "软清脉冲拍": pulse["节拍"] if pulse else None,
            "明细": checks,
        }

    def run_drill(self, code: str) -> dict[str, Any]:
        meta = next((d for d in DRILLS if d["编号"] == code), None)
        if not meta:
            raise ValueError(f"未知演阵 {code}")
        sim = self.run_sim()
        self.stats.drill_count += 1
        ok = False
        detail = ""
        last_rows = sim.get("节拍") or []
        last = last_rows[-1] if last_rows else None
        if code == "A08":
            ok = bool(sim.get("通过"))
            detail = sim.get("日志摘要") or ""
        elif code == "A01":
            ok = any(r["空"] == "是" and r["水位"] == 0 and r["深度档"] == 0 for r in last_rows)
            detail = "空读段可见" if ok else "未见空水位零"
        elif code == "A05":
            ok = any(r["满"] == "是" and r["水位"] == 8 and r["深度档"] == 0 for r in last_rows)
            detail = "浅环满态可见" if ok else "未见满态"
        elif code == "A06":
            # 浅环段内出现复位清零（满态之后再空）
            saw_full = False
            ok = False
            for r in last_rows:
                if r["深度档"] == 0 and r["满"] == "是":
                    saw_full = True
                if saw_full and r["深度档"] == 0 and r["水位"] == 0 and r["空"] == "是":
                    ok = True
                    break
            detail = "复位清零可见" if ok else "复位后未清零"
        elif code == "A07":
            ok = any(r["深度档"] == 1 and r["水位"] == 10 for r in last_rows)
            detail = "中环十写入队可见" if ok else "未见中环水位十"
        elif code == "A03":
            ok = any(r["深度档"] == 0 and r["水位"] == 5 for r in last_rows)
            detail = "五写入队可见" if ok else "未见水位五"
        elif code == "A04":
            ok = any(r["深度档"] == 0 and r["水位"] == 3 for r in last_rows)
            detail = "半出队回落可见" if ok else "未见水位三"
        elif code == "A02":
            # 满后继续写水位不变：找满态后续同水位
            ok = False
            for i, r in enumerate(last_rows):
                if r["满"] == "是" and r["深度档"] == 0:
                    for r2 in last_rows[i + 1 : i + 4]:
                        if r2["水位"] == r["水位"]:
                            ok = True
                            break
                if ok:
                    break
            detail = "满写抑制可见" if ok else "未见满写抑制"
        elif code == "A09":
            ok = any(r["深度档"] == 2 and r["水位"] == 20 for r in last_rows)
            detail = "深环二十写入队可见" if ok else "未见深环水位二十"
        elif code == "A10":
            ok = any(r["深度档"] == 2 and r["水位"] == 12 for r in last_rows)
            detail = "深环半出回落可见" if ok else "未见深环水位十二"
        elif code == "A11":
            ok = any(r["满"] == "是" and r["几乎满"] == "是" and r["深度档"] == 0 for r in last_rows)
            detail = "几乎满线可见" if ok else "未见几乎满"
        elif code == "A12":
            ok = any(r["满"] == "是" and r["水位"] == 8 and r["深度档"] == 0 for r in last_rows)
            detail = "同拍读写后满态仍可见" if ok else "未见满态守恒"
        elif code in ("A13", "A14", "A15", "A16"):
            sf = self.soft_flush_view()
            key = {
                "A13": "软清脉冲",
                "A14": "清后首读脏数(红态)",
                "A15": "软硬轨迹对拍",
                "A16": "邻档禁串-深环不误清",
            }[code]
            hit = next((c for c in sf["明细"] if c["项"] == key), None)
            ok = bool(hit and hit["通过"]) and sim.get("失败条数", 1) == 0
            detail = hit["说明"] if hit else "缺核对项"
        else:
            ok = bool(sim.get("通过"))
            detail = "整包仿真口径"
        return {
            "编号": code,
            "标题": meta["标题"],
            "核对通过": ok and sim.get("失败条数", 1) == 0 if code != "A08" else ok,
            "说明": detail,
            "耗时毫秒": sim.get("耗时毫秒"),
            "进程异常": 0,
        }

    def run_all_drills(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        rows = [self.run_drill(d["编号"]) for d in DRILLS]
        ms = (time.perf_counter() - t0) * 1000
        fails = sum(1 for r in rows if not r["核对通过"])
        return {
            "明细": rows,
            "未过条数": fails,
            "耗时毫秒": round(ms, 2),
            "进程异常合计": self.stats.process_faults,
            "整批通过": fails == 0,
        }
