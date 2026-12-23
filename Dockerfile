FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 BOT_HOME=/state
WORKDIR /bot
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -m runner && mkdir /state && chown runner /state
COPY src ./src
COPY config ./config
USER runner
CMD ["python","-m","src.main","--offline"]
