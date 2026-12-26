# Stands in for the EC2 machine: Amazon Linux 2023 with systemd, on which server.sh installs Docker as it does for real.
FROM amazonlinux:2023
RUN dnf install -y -q systemd awscli-2 git tar gzip util-linux procps-ng findutils dnsmasq && dnf clean all
# A swap file would be switched on for the whole PC
RUN printf '#!/bin/sh\necho "swapon $*: left out in the test"\n' >/usr/local/sbin/swapon && chmod +x /usr/local/sbin/swapon
# Waits two minutes for a network that Docker manages here
RUN systemctl mask systemd-networkd-wait-online.service
CMD ["/usr/sbin/init"]
# For a secret that is not there AWS says "access denied" to the server's role, moto "not found"
RUN printf '#!/bin/bash\n/usr/bin/aws "$@" 2> >(sed "s/ResourceNotFoundException/AccessDeniedException/" >&2)\n' >/usr/local/bin/aws && chmod +x /usr/local/bin/aws
