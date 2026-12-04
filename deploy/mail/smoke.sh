#!/usr/bin/env bash
set -euo pipefail
image="${1:?exact image required}"
name="tgtumbler-mail-smoke-$$"
docker run --network none --name "$name" -d "$image" >/dev/null
cleanup() {
  rc=$?
  trap - EXIT
  if test "$rc" != 0; then docker logs --tail 100 "$name" >&2 || true; fi
  docker rm -f "$name" >/dev/null
  exit "$rc"
}
trap cleanup EXIT
ready=0
for i in $(seq 1 30); do
  if test "$(docker inspect --format '{{.State.Health.Status}}' "$name")" = healthy; then ready=1; break; fi
  sleep 2
done
test "$ready" = 1
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$name")" = none
test "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$name")" = 0
if docker exec "$name" postconf -M | awk '$2=="inet"{found=1}END{exit !found}'; then exit 1; fi
printf '%s\n' 'From: campaign@hentaigay.org' 'To: mail-test@example.invalid' 'Subject: isolated queue acceptance' 'Message-ID: <ci-mail-smoke@hentaigay.org>' '' 'No real recipient.' | docker exec -i --user nobody:nogroup "$name" /usr/sbin/sendmail -i -f campaign@hentaigay.org -- mail-test@example.invalid
for i in $(seq 1 20); do
  queue_id="$(docker exec "$name" postqueue -j | python3 -c 'import json,sys; rows=[json.loads(l) for l in sys.stdin if l.strip()]; print(next((r["queue_id"] for r in rows if any(v["address"]=="mail-test@example.invalid" for v in r.get("recipients",[]))),""))')"
  if test -n "$queue_id" && docker exec "$name" postcat -q "$queue_id" | grep -F 'DKIM-Signature:' >/dev/null; then
    echo SEND_ONLY_ISOLATED_QUEUE_DKIM=PASS
    exit 0
  fi
  sleep 1
done
echo MAIL_QUEUE_DKIM_UNVERIFIED >&2
exit 1
