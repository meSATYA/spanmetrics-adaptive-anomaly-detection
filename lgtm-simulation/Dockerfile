FROM python:3.12-slim
WORKDIR /app
COPY span_anomaly_detector.py lgtm-simulation/simulator.py ./
RUN pip install --no-cache-dir prometheus-client==0.21.0
EXPOSE 8000
CMD ["python", "simulator.py"]
