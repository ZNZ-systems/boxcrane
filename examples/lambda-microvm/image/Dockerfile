# The packages of engine/ubuntu/provision, so that a command finds the same Linux as in a workspace on the Mac.
FROM public.ecr.aws/docker/library/ubuntu:24.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get -qq update && apt-get install -y -qq --no-install-recommends ca-certificates xz-utils tini procps hostname less file time sudo curl git rsync tmux unzip zip jq ripgrep build-essential pkg-config python3 python3-venv python3-pip iproute2 iptables iputils-ping e2fsprogs openssl docker.io docker-compose-v2 docker-buildx && apt-get clean && rm -rf /var/lib/apt/lists/*
RUN useradd -m -s /bin/bash -G docker agent && echo 'agent ALL=(ALL) NOPASSWD: ALL' >/etc/sudoers.d/agent && chmod 440 /etc/sudoers.d/agent
RUN case "$(uname -m)" in aarch64) a=arm64 ;; x86_64) a=x64 ;; esac && curl -fsSL --retry 3 "https://nodejs.org/dist/v24.24.0/node-v24.24.0-linux-$a.tar.xz" | tar -C /usr/local --strip-components=1 -xJ && node --version
COPY runner.py /usr/local/bin/runner.py
EXPOSE 8080
CMD ["tini", "--", "python3", "/usr/local/bin/runner.py"]
