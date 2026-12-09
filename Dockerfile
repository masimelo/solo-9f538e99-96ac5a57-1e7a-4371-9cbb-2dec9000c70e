FROM python:3.12-slim-bookworm

# 固定 Debian bookworm：apt 源中的 iverilog 11 / yosys 0.23 与本项目实测版本一致
ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

# Icarus Verilog（网页仿真）+ Yosys + ABC（LUT4 综合核对）
RUN apt-get update && apt-get install -y --no-install-recommends \
        iverilog \
        yosys \
        ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 先装 Python 依赖（利用层缓存）
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# 拷贝工程
COPY . /app

# 构建期自验证：
#   1) 原测光模块 6 组网页/自检样例的 Icarus 仿真与黄金核对（端口/时序保持不变）；
#   2) 双波段配对模块 6 组场景（8 拍错位/缺行恢复/中途复位/紧接角/随机）仿真核对；
#   3) 两个模块分别 Yosys 映射 4 输入 LUT：无锁存器、最长路径 <=24 级；
#      配对模块额外核对像素暂存合计 <=20 字节（设计值恰好 20）。
# 产物写入 /app/artifacts，供网页“综合核对”面板读取（首页与 /pair 页）。
RUN python3 sim/run_check.py \
    && python3 sim/run_pair_check.py \
    && python3 sim/pair_fuzz.py 40 \
    && python3 scripts/synth_check.py \
    && python3 scripts/pair_synth_check.py

EXPOSE 8000
CMD ["python3", "webapp/app.py"]
