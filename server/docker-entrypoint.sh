#!/bin/sh
# Give jrun the service account's credentials the same way a jiuding pod does:
# /etc/accesskey/{user-ak,user-sk} (base64), read by jrun's REST client.
set -eu

: "${AIRS_AK:?AIRS_AK is required}"
: "${AIRS_SK:?AIRS_SK is required}"

mkdir -p /etc/accesskey
umask 077
printf '%s' "$AIRS_AK" | base64 | tr -d '\n' > /etc/accesskey/user-ak
printf '%s' "$AIRS_SK" | base64 | tr -d '\n' > /etc/accesskey/user-sk
umask 022

exec "$@"
