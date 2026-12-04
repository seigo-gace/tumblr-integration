FROM debian:bookworm-slim
RUN set -eu; printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod 755 /usr/sbin/policy-rc.d; \
    printf '%s\n' 'postfix postfix/main_mailer_type select Internet Site' 'postfix postfix/mailname string hentaigay.org' | debconf-set-selections; \
    apt-get update; DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends postfix opendkim opendkim-tools ca-certificates; \
    rm -rf /var/lib/apt/lists/* /usr/sbin/policy-rc.d
COPY opendkim.conf /etc/opendkim.conf
COPY start.sh /usr/local/bin/tgtumbler-mail-start
RUN chmod 755 /usr/local/bin/tgtumbler-mail-start
LABEL com.gace.role="tgtumbler-send-only-mail"
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s CMD postfix status >/dev/null 2>&1 && test -s /run/opendkim/opendkim.pid && kill -0 "$(cat /run/opendkim/opendkim.pid)" && test -s /var/lib/tgtumbler-mail/dkim/campaign.private || exit 1
ENTRYPOINT ["/usr/local/bin/tgtumbler-mail-start"]
