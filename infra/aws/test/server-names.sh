#!/usr/bin/env bash
# Names of the stand-ins for the containers inside the test machine. Again after every restart of it.
set -euo pipefail
export MSYS_NO_PATHCONV=1
names='' own=$(docker inspect -f '{{(index .NetworkSettings.Networks "archi-setup-aws").IPAddress}}' archi-setup-server)
for c in source-files target-files; do   # with a dot: Docker does not pass on names without one
    names+=" --address=/$c.test/$(docker inspect -f '{{(index .NetworkSettings.Networks "archi-setup_default").IPAddress}}' archi-setup-$c-1)"
done
docker exec archi-setup-server bash -c "mkdir -p /etc/docker /opt/archi && dnsmasq --listen-address=$own --bind-interfaces --no-hosts$names &&
    printf '{\"dns\": [\"$own\"], \"insecure-registries\": [\"registry.test:5000\"]}' >/etc/docker/daemon.json"
