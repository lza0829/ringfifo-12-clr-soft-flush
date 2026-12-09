# -*- coding: utf-8 -*-
"""后端接口在环测试：仿真/综合/演阵/软清/导出/计数，python 用 -I 运行。"""
import os
import sys

# 让无 root 解包的 EDA 工具可被 shutil.which 找到
os.environ["PATH"] = "/workspace/tools/bin:" + os.environ.get("PATH", "")
os.environ["环队目录"] = "/workspace"

sys.path.insert(0, "/workspace/backend")
from starlette.testclient import TestClient  # noqa: E402
from app.main import app, ws  # noqa: E402

c = TestClient(app)
fails = []


def check(name, cond, extra=""):
    print(f"[{'PASS' if cond else 'FAIL'}] {name} {extra}")
    if not cond:
        fails.append(name)


st0 = c.get("/api/status").json()
print("进轮 仿真次数=%d 综合次数=%d" % (st0["仿真次数"], st0["综合次数"]))

# 仿真
sim = c.post("/api/sim/run").json()["仿真"]
check("仿真通过且零失败", sim["通过"] and sim["失败条数"] == 0, f"失败={sim['失败条数']} 耗时={sim['耗时毫秒']}ms")
check("仿真有节拍", len(sim["节拍"]) > 0, f"节拍={len(sim['节拍'])}")
row0 = sim["节拍"][0]
check("ROW含软清/段标/态色字段", all(k in row0 for k in ("软清脉冲", "硬复位", "段标", "态色")), str(sorted(row0.keys())))

# 综合
syn = c.post("/api/synth/run").json()["综合"]
check("综合通过零锁存", syn["通过"] and syn["锁存告警"] == 0, f"锁存={syn['锁存告警']} 耗时={syn['耗时毫秒']}ms")

# 软清接口
sf = c.get("/api/soft-flush").json()
check("软清整项核对通过", sf["核对通过"], "")
for item in sf["明细"]:
    check("软清·" + item["项"], item["通过"], item["说明"])

# 水位牌同轮一致
lvl = c.get("/api/level").json()
check("水位牌软清归零与接口同轮", lvl["软清归零"] == sf["核对通过"] is True,
      f"脉冲拍={lvl['软清脉冲拍']} 拍水位={lvl['软清拍水位']} 空={lvl['软清拍空']} 满={lvl['软清拍满']}")
check("软清拍水位牌归零空真满假", lvl["软清拍水位"] == 0 and lvl["软清拍空"] == "是" and lvl["软清拍满"] == "否")
check("红绿首拍时间戳可分", lvl["绿态首拍"] is not None and lvl["红态首拍"] is not None and
      lvl["绿态首拍"] <= lvl["红态首拍"], f"绿={lvl['绿态首拍']} 红={lvl['红态首拍']}")

# 演阵 A13-A16
for code in ("A13", "A14", "A15", "A16"):
    r = c.post("/api/drill/run", json={"编号": code}).json()["结果"]
    check(f"演阵 {code} {r['标题']}", r["核对通过"], r["说明"])

# 全部演阵（含老 A01-A12 回归）
allr = c.post("/api/drill/run-all").json()
check("整批演阵零未过", allr["未过条数"] == 0, f"未过={allr['未过条数']} 共{len(allr['明细'])}阵")

# 导出摘要
exp = c.get("/api/export/summary").json()
check("导出整包通过", exp["整包通过"])
check("导出含软清红绿态", "软清空" in exp["正文"] and "红态" in exp["正文"] and "绿态" in exp["正文"])
check("导出软清结论与接口一致", exp["软清"]["核对通过"] == sf["核对通过"])
check("导出带时间戳", bool(exp.get("时间戳")))

# 门闩全过
gates = c.get("/api/limits").json()["门槛"]
check("五门全过", all(g["通过"] for g in gates.values()), str({k: g["通过"] for k, g in gates.items()}))

# 计数只增不减、异常为零
st1 = c.get("/api/status").json()
check("仿真次数比进轮高", st1["仿真次数"] > st0["仿真次数"], f"{st0['仿真次数']} -> {st1['仿真次数']}")
check("综合次数比进轮高", st1["综合次数"] > st0["综合次数"], f"{st0['综合次数']} -> {st1['综合次数']}")
check("进程异常为零", st1["进程异常"] == 0, f"异常={st1['进程异常']}")
check("耗时在预算内", sim["耗时毫秒"] <= 15000 and syn["耗时毫秒"] <= 30000,
      f"sim={sim['耗时毫秒']} synth={syn['耗时毫秒']}")

print("\n==== %s ====" % ("全部通过" if not fails else f"{len(fails)} 项失败: {fails}"))
sys.exit(1 if fails else 0)
