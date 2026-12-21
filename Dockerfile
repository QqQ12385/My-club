# ============================================================
# 统一消息中心 —— Docker 镜像
# 后端：FastAPI + uvicorn（app/main.py）
# 前端：Vue3 构建产物（UI/unified-msg-ui-vue/dist，由后端托管）
# ============================================================
FROM python:3.11-slim

# 避免 Python 写字节码、输出实时刷新、UTF-8
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    TZ=Asia/Shanghai

WORKDIR /app

# 先装依赖（利用 Docker 层缓存；requirements.txt 不变时不重装）
COPY 后端/requirements.txt ./后端/requirements.txt
RUN pip install --no-cache-dir -r ./后端/requirements.txt

# 复制后端代码
COPY 后端/app ./后端/app

# 复制前端构建产物（后端 main.py 通过相对路径 UI/unified-msg-ui-vue/dist 托管）
COPY UI/unified-msg-ui-vue/dist ./UI/unified-msg-ui-vue/dist

# 数据目录（SQLite 持久化，通过 UMC_DB_PATH 指定，挂载卷覆盖）
RUN mkdir -p /data /app/后端/app/uploads /app/后端/backups
ENV UMC_DB_PATH=/data/unified_msg.db

EXPOSE 8080

# 后端代码在 /app/后端/app，uvicorn 的 app.main:app 需以 /app/后端 为工作目录
# （main.py 内部用 __file__ 定位仓库根，改用绝对路径，不受此 WORKDIR 影响）
WORKDIR /app/后端

# 默认以模拟/演示模式启动（不填密钥也能跑通闭环）；
# 真实平台密钥通过 docker-compose 的 environment / .env 注入。
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
