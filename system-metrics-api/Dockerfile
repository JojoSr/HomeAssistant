ARG BUILD_FROM=python:3.12-alpine
FROM ${BUILD_FROM}

# psutil needs compiling on Alpine
RUN apk add --no-cache gcc musl-dev linux-headers

WORKDIR /app
COPY app/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && apk del gcc musl-dev linux-headers

COPY app/ /app/
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8099
ENTRYPOINT ["/entrypoint.sh"]
