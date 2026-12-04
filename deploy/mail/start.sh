#!/bin/sh
set -eu
umask 077
keydir=/var/lib/tgtumbler-mail/dkim
mkdir -p "$keydir" /run/opendkim
chown root:opendkim "$keydir"
chmod 750 "$keydir"
chown opendkim:opendkim /run/opendkim
chmod 750 /run/opendkim
if [ ! -e "$keydir/campaign.private" ]; then
    test ! -e "$keydir/campaign.txt"
    opendkim-genkey -b 2048 -D "$keydir" -d hentaigay.org -s campaign
fi
test -f "$keydir/campaign.private" && test -f "$keydir/campaign.txt"
chown opendkim:opendkim "$keydir/campaign.private"
chmod 600 "$keydir/campaign.private"
chmod 644 "$keydir/campaign.txt"
postconf -e 'myhostname = mail.hentaigay.org' 'myorigin = hentaigay.org' 'mydestination =' 'relayhost =' 'inet_interfaces = loopback-only' 'inet_protocols = ipv4' 'smtp_tls_security_level = may' 'smtp_tls_CAfile = /etc/ssl/certs/ca-certificates.crt' 'mynetworks = 127.0.0.0/8' 'smtpd_relay_restrictions = reject' 'non_smtpd_milters = inet:127.0.0.1:8891' 'milter_default_action = tempfail' 'milter_protocol = 6' 'authorized_submit_users = nobody, root' 'maximal_queue_lifetime = 1d' 'bounce_queue_lifetime = 0' 'notify_classes ='
postconf -M -X smtp/inet
# Refuse to start if any SMTP/other inet listener is enabled.
if postconf -M | awk '$2 == "inet" { found=1 } END { exit !found }'; then
    echo MAIL_INET_LISTENER_FORBIDDEN >&2; exit 1
fi
postfix check
opendkim -x /etc/opendkim.conf
exec postfix start-fg
