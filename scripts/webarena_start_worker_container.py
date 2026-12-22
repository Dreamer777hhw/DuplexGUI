#!/usr/bin/env python3
"""Start one isolated WebArena site container for a DuplexBench worker."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

import requests

from webarena_verified.environments.container import ContainerManager
from webarena_verified.types.task import WebArenaSite


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", required=True, choices=[site.value for site in WebArenaSite])
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--env-ctrl-port", required=True, type=int)
    parser.add_argument("--container-name", required=True)
    parser.add_argument("--timeout", type=int, default=360)
    args = parser.parse_args()

    manager = ContainerManager(site=WebArenaSite(args.site))
    # GitLab's image entrypoint rewrites nginx['listen_port'] to the external
    # URL's port. Worker replicas use a distinct host port, so the container
    # must listen on that same port and publish host_port:container_port.
    # The stock container config pins the internal port at 8023, which makes
    # replicas on 9023 accept connections on an unpublished port.
    if args.site == WebArenaSite.GITLAB.value:
        manager.config = manager.config.model_copy(
            update={"container_port": args.port}
        )
    # ContainerManager's public CLI currently fixes this name per site. The
    # worker scheduler supplies a unique name while preserving its image,
    # volume, health-check, and env-control setup.
    manager.container_name = args.container_name
    gitlab_health_source = None
    if args.site == WebArenaSite.GITLAB.value:
        # GitLab's env-ctrl image probes localhost:8023 internally even when
        # its entrypoint rewrites nginx to a worker-specific port. Start the
        # container, then wait on the actual published GitLab URL instead.
        result = manager.start(
            port=args.port,
            env_ctrl_port=args.env_ctrl_port,
            wait=False,
            timeout=args.timeout,
        )
        session = requests.Session()
        session.trust_env = False
        health_url = result.url.rstrip("/") + manager.config.health_check_path
        deadline = time.monotonic() + args.timeout
        last_error = "no response"
        while time.monotonic() < deadline:
            http_ready = False
            try:
                response = session.get(health_url, timeout=10)
                if response.status_code < 500:
                    http_ready = True
                else:
                    last_error = f"HTTP {response.status_code}"
            except requests.RequestException as exc:
                last_error = str(exc)
            failed_probe = False
            try:
                health = subprocess.run(
                    [
                        "docker", "inspect", "--format",
                        "{{if .State.Health}}{{.State.Health.Status}} {{.State.Health.FailingStreak}}{{else}}none 0{{end}}",
                        result.container_name,
                    ],
                    text=True,
                    capture_output=True,
                    timeout=5,
                    check=False,
                )
                state = health.stdout.strip() if health.returncode == 0 else "unknown"
                container_health, _, failures = state.partition(" ")
                failed_probe = failures.isdecimal() and int(failures) > 0
            except (OSError, subprocess.TimeoutExpired):
                container_health = "unknown"
            if http_ready and container_health in {"healthy", "none"}:
                gitlab_health_source = "docker"
                break
            if http_ready and container_health == "starting" and failed_probe:
                # After the first failed scheduled probe, use the image's
                # check now instead of waiting for Docker's next minute tick.
                try:
                    probe = subprocess.run(
                        ["docker", "exec", result.container_name, "/opt/gitlab/bin/gitlab-healthcheck",
                         "--fail", "--max-time", "10"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=15,
                        check=False,
                    )
                    if probe.returncode == 0 and session.get(health_url, timeout=10).status_code < 500:
                        gitlab_health_source = "on_demand"
                        break
                except (OSError, requests.RequestException, subprocess.TimeoutExpired):
                    pass
            last_error = f"{last_error}; Docker health={container_health}"
            time.sleep(2)
        else:
            print(
                f"GitLab worker failed to become ready at {health_url}: {last_error}",
                file=sys.stderr,
            )
            raise SystemExit(os.EX_TEMPFAIL)
    else:
        result = manager.start(
            port=args.port,
            env_ctrl_port=args.env_ctrl_port,
            wait=True,
            timeout=args.timeout,
        )
    print(json.dumps({
        "container_name": result.container_name,
        "url": result.url,
        "env_ctrl_url": result.env_ctrl_url,
        "host_port": result.host_port,
        "env_ctrl_host_port": result.env_ctrl_host_port,
        **({"gitlab_health_source": gitlab_health_source} if gitlab_health_source is not None else {}),
    }))


if __name__ == "__main__":
    main()
