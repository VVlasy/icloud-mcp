#!/usr/bin/env bash
# Starts Dovecot (IMAP), an SMTP sink and Radicale (CalDAV) for local integration tests.
# Needs root, `apt install dovecot-imapd`, and `pip install radicale aiosmtpd`.
set -euo pipefail
D=/tmp/icmcp-dev; HERE="$(cd "$(dirname "$0")" && pwd)"
rm -rf $D; mkdir -p $D/run $D/mail $D/collections
id vmail >/dev/null 2>&1 || useradd -r -M vmail
chown -R vmail:vmail $D/mail
echo "test:testpass" > $D/users
# Dovecot 2.4 reads a different configuration language than 2.3: one file for each.
case "$(dovecot --version)" in 2.[0-3].*) CONF="$HERE/dovecot.conf" ;; *) CONF="$HERE/dovecot-2.4.conf" ;; esac
if ! dovecot -c "$CONF" >$D/dovecot-start.log 2>&1 </dev/null; then
  echo "Dovecot $(dovecot --version) did not start with $CONF:"; cat $D/dovecot-start.log; exit 1
fi
setsid nohup python "$HERE/smtp_sink.py" >$D/smtp.log 2>&1 </dev/null &
setsid nohup python -m radicale --config "$HERE/radicale.conf" >$D/radicale.log 2>&1 </dev/null &
sleep 3
echo "IMAP 127.0.0.1:1143 | SMTP 127.0.0.1:1025 | CalDAV http://127.0.0.1:5232  (user: test / pass: testpass)"
echo "Then: pytest tests/integration"
