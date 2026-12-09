# 工具链与核对（12-clr-soft-flush）

本目录脚本与包装用于在无 root 环境下跑通 iverilog / vvp / yosys，并对软清空做双路径对拍核对。

## 1. 无 root 安装 EDA 工具链（一次性）

容器内若已用 `backend/Dockerfile`（apt 安装 iverilog/yosys）则可跳过本节。
本机无 sudo 时，用 apt 下载 deb 后解包到用户目录：

```sh
mkdir -p /tmp/eda/debs /tmp/eda/apt/lists/partial /tmp/eda/apt/cache/archives/partial
: > /tmp/eda/status
cat > /tmp/eda/apt.conf <<'EOF'
Dir::State::Lists "/tmp/eda/apt/lists";
Dir::Cache "/tmp/eda/apt/cache";
Dir::State::status "/tmp/eda/status";
EOF
apt-get -c /tmp/eda/apt.conf update
cd /tmp/eda/debs
apt-get -c /tmp/eda/apt.conf download iverilog yosys berkeley-abc libtcl8.6
for f in *.deb; do dpkg-deb -x "$f" /tmp/eda/root; done
```

`tools/bin/{iverilog,vvp,yosys}` 是自包含包装脚本：
- iverilog 编译期前缀与解包布局不一致，用 `-B` 指定子工具目录；
- vvp 用 `-M` 指定 VPI 模块目录；
- yosys 的 ABC 子进程按 PATH 查找，包装内补入解包 bin 目录与库路径。

把包装目录加入 PATH 即可让后端 `shutil.which` 裸调用生效：

```sh
export PATH=/workspace/tools/bin:$PATH
iverilog -V && vvp -V && yosys -V
```

## 2. 双路径对拍核对

离线（脚本内部各跑一次仿真+综合，两条独立路径）：

```sh
python3 -I tools/verify_soft_flush.py --root /workspace
```

在线（对运行中的后端打接口，核页面水位牌/导出/接口同轮一致）：

```sh
python3 -I tools/verify_soft_flush.py --root /workspace --api http://127.0.0.1:13020
```

两条路径都必须独立核到「软清归零」，退出码 0 表示通过。

## 3. 后端接口在环测试

```sh
python3 -m venv /tmp/eda/venv
/tmp/eda/venv/bin/pip install -r backend/requirements.txt httpx
/tmp/eda/venv/bin/python -I tools/backend_api_check.py
```

覆盖：仿真/综合计数只增、五门全过、演阵 A13–A16 与 A01–A12 回归、导出红绿态、同轮一致、异常为零、耗时预算。

## 4. 负例（变异）自检

- 软清只亮旗不改占用：flush 分支不复位指针 → 期望核对失败；
- 用硬复位冒充软清：flush 内部拉异步复位，存储体被清，清后首读变 `00` → 红态核对失败。

两类坏版本均已验证会被测试台与双路径核账同时抓出。
