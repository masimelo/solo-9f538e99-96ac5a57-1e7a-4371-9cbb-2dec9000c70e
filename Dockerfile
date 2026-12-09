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
#   1) 两组网页样例 + 额外复位/随机场景的 Icarus 仿真与黄金核对；
#   2) Yosys 映射 4 输入 LUT，核对无锁存器、最长路径 <=24 级。
# 产物写入 /app/artifacts，供网页“综合核对”面板读取。
RUN python3 sim/run_check.py \
    && python3 scripts/synth_check.py

EXPOSE 8000
CMD ["python3", "webapp/app.py"]
