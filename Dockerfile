FROM python:3.11-slim-bookworm

# System libraries Camoufox's bundled (hardened) Firefox needs to run
# headless. NOTE: this list is a best-effort based on standard headless
# Firefox/Playwright docker requirements — if Camoufox still fails to launch
# inside the `worker` container, check its logs; the crawler falls back to a
# plain curl_cffi warm-up (higher ban risk) when Camoufox is unavailable, so
# the rest of the stack keeps working either way.
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget ca-certificates \
    libgtk-3-0 libx11-xcb1 libasound2 libdbus-glib-1-2 libxt6 \
    libnss3 libnspr4 libxss1 libxrandr2 libxcomposite1 libxdamage1 \
    libxfixes3 libxcursor1 libxi6 libpangocairo-1.0-0 libpango-1.0-0 \
    libcairo2 libatk1.0-0 libatk-bridge2.0-0 libcups2 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN python -m camoufox fetch || true

COPY . .

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]
