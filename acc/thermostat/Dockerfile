# Acceptance environment: a simulated HomeKit thermostat (stands in for the Honeywell Lyric T6).
FROM python:3.13-slim
RUN pip install --no-cache-dir HAP-python==4.9.2
CMD ["python3", "-u", "/acc/thermostat.py"]
