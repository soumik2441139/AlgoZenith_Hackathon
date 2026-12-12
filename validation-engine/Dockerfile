FROM gcc:13.5.0-bookworm

RUN apt-get update \
    && apt-get install --no-install-recommends -y python3 \
    && rm -rf /var/lib/apt/lists/*

LABEL io.codedna.sandbox.protocol="1"
COPY sandbox_launcher.py /usr/local/lib/codedna-sandbox.py
WORKDIR /sandbox
USER 65534:65534
ENTRYPOINT ["/usr/bin/python3", "-I", "/usr/local/lib/codedna-sandbox.py"]
