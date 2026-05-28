# --- Stage 1: grab MySQL 8.0 client binaries from Oracle's official image ---
FROM mysql:8.0 AS mysql-donor

# --- Stage 2: build the actual container ---
FROM python:3.12-slim

# Copy MySQL 8.0 client binaries from the official Oracle image.
# The python:3.12-slim base already has compatible versions of all
# required shared libs (libssl3, libcrypto3, libz, libstdc++,
# libtinfo, libncurses).  This avoids the expired GPG key in
# mysql-apt-config entirely.
COPY --from=mysql-donor /usr/bin/mysqldump /usr/bin/mysqldump
COPY --from=mysql-donor /usr/bin/mysql /usr/bin/mysql

# The mysql binary needs libncurses.so.6 which isn't in python:3.12-slim
# (it ships libncursesw.so.6 instead).  Install the minimal package.
RUN apt-get update && \
    apt-get install -y --no-install-recommends libncurses6 && \
    apt-get clean && \
    rm -rf /var/lib/apt/lists/*

# Download the RDS combined CA bundle for SSL verification
RUN mkdir -p /opt/ssl && \
    python -c "import urllib.request; urllib.request.urlretrieve('https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem', '/opt/ssl/global-bundle.pem')"

# Install Python dependencies
RUN pip install --no-cache-dir boto3 pymysql

WORKDIR /app
COPY refresh.py anonymizer.py pruner.py column_registry.py .

ENTRYPOINT ["python", "refresh.py"]
