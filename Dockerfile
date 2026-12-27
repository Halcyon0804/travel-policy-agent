FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TRAVEL_DATA=/app/data
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt && useradd --create-home traveller && mkdir data && chown traveller data
COPY agent.py planner.py router.py policy.py server.py ./
COPY web/ ./web/
USER traveller
EXPOSE 8770
CMD ["python","-m","uvicorn","server:app","--host","0.0.0.0","--port","8770"]
