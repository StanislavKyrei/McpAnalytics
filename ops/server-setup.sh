#!/usr/bin/env bash
# One-time VPS preparation for tg-reader (Ubuntu LTS). Run as root:
#   bash server-setup.sh          (first login as root)
#   sudo bash server-setup.sh     (re-run as deploy; the script is idempotent)
# Creates user `deploy` (uid 1000) with root's SSH keys, sudo, docker group;
# 2 GB swap; Docker + compose plugin; ufw (deny incoming; OpenSSH, 80, 443);
# /srv/tg-reader owned by deploy. SSH hardening goes last and only after the
# deploy key has been verified, so a failure never locks the author out.
set -euo pipefail

USER_NAME=deploy
USER_UID=1000
APP_DIR=/srv/tg-reader
SWAP_FILE=/swapfile
SWAP_SIZE=2G
SWAP_MIN_KB=1900000 # existing swap >= ~1.8 GiB counts as done
SSHD_DROPIN=/etc/ssh/sshd_config.d/00-tg-reader.conf # first file wins in sshd

die() {
  echo "ERROR: $*" >&2
  exit 1
}
step() { echo "==> $*"; }

# --- preconditions ---------------------------------------------------------
[ "$(id -u)" -eq 0 ] || die "run as root (or: sudo bash $0)"
# shellcheck disable=SC1091 # system file of the server, not in the repo
. /etc/os-release
[ "${ID:-}" = ubuntu ] || die "Ubuntu LTS expected, found '${ID:-unknown}'"
export DEBIAN_FRONTEND=noninteractive

step "base packages"
apt-get update -q
apt-get install -y -q ca-certificates curl git ufw openssh-server sudo

# Key = "type base64" only; options (e.g. a provider's command="...") and
# comments are dropped so that deploy can really log in with the same key.
extract_keys() {
  awk '!/^[[:space:]]*(#|$)/ {
    for (i = 1; i < NF; i++)
      if ($i ~ /^(ssh-|ecdsa-sha2-|sk-)/ && $(i + 1) ~ /^AAAA/) { print $i " " $(i + 1); next }
  }' "$1" 2>/dev/null || true
}

# --- user deploy -----------------------------------------------------------
step "user $USER_NAME (uid $USER_UID)"
if id "$USER_NAME" >/dev/null 2>&1; then
  [ "$(id -u "$USER_NAME")" -eq "$USER_UID" ] ||
    die "user $USER_NAME exists with uid $(id -u "$USER_NAME"), expected $USER_UID"
else
  other=$(getent passwd "$USER_UID" | cut -d: -f1 || true)
  [ -z "$other" ] || die "uid $USER_UID is taken by '$other'; remove or renumber it, then re-run"
  useradd --uid "$USER_UID" --user-group --create-home --shell /bin/bash "$USER_NAME"
fi
home=$(getent passwd "$USER_NAME" | cut -d: -f6)

step "SSH keys of root -> $USER_NAME"
auth="$home/.ssh/authorized_keys"
install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "$home/.ssh"
touch "$auth"
root_keys=$(extract_keys /root/.ssh/authorized_keys)
if [ -n "$root_keys" ]; then
  while IFS= read -r key; do
    grep -qF "$key" "$auth" || echo "$key" >>"$auth"
  done <<<"$root_keys"
fi
chown "$USER_NAME:$USER_NAME" "$auth"
chmod 600 "$auth"
# Verify before anything can lock the author out.
[ -n "$(extract_keys "$auth")" ] ||
  die "no SSH key for $USER_NAME: put your public key into /root/.ssh/authorized_keys and re-run"
if [ -n "$root_keys" ]; then
  while IFS= read -r key; do
    grep -qF "$key" "$auth" || die "root key not copied to $auth"
  done <<<"$root_keys"
fi

# deploy has no password, so sudo must not ask for one. The docker group is
# root-equivalent anyway; sudo is the only root access once root login is off.
step "sudo for $USER_NAME"
sudoers=/etc/sudoers.d/$USER_NAME
echo "$USER_NAME ALL=(ALL) NOPASSWD:ALL" >"$sudoers.tmp"
chmod 440 "$sudoers.tmp"
visudo -cqf "$sudoers.tmp" || {
  rm -f "$sudoers.tmp"
  die "sudoers check failed"
}
mv "$sudoers.tmp" "$sudoers"

# --- swap ------------------------------------------------------------------
step "swap $SWAP_SIZE"
swap_kb=$(awk '/^SwapTotal:/ {print $2}' /proc/meminfo)
if [ "$swap_kb" -lt "$SWAP_MIN_KB" ] && ! swapon --show=NAME --noheadings | grep -qx "$SWAP_FILE"; then
  [ -f "$SWAP_FILE" ] || fallocate -l "$SWAP_SIZE" "$SWAP_FILE"
  chmod 600 "$SWAP_FILE"
  mkswap "$SWAP_FILE" >/dev/null
  swapon "$SWAP_FILE"
fi
if [ -f "$SWAP_FILE" ] && ! grep -q "^$SWAP_FILE " /etc/fstab; then
  echo "$SWAP_FILE none swap sw 0 0" >>/etc/fstab
fi

# --- Docker (official apt repository) --------------------------------------
step "Docker + compose plugin"
if ! docker compose version >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME:-$VERSION_CODENAME} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
systemctl enable --now docker
usermod -aG docker "$USER_NAME"

step "$APP_DIR"
install -d -m 755 -o "$USER_NAME" -g "$USER_NAME" "$APP_DIR"

# --- firewall --------------------------------------------------------------
# The OpenSSH profile is port 22; another sshd port would be cut off.
step "ufw"
mkdir -p /run/sshd # sshd -t/-T need it; absent while ssh.socket waits
ssh_port=$(sshd -T 2>/dev/null | awk '$1 == "port" {print $2; exit}' || true)
[ "${ssh_port:-22}" = 22 ] || die "sshd listens on port $ssh_port, ufw OpenSSH profile allows only 22"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null

# --- SSH hardening (last) ----------------------------------------------------
step "sshd: key only, no root login"
grep -Eq '^[[:space:]]*Include[[:space:]]+/etc/ssh/sshd_config\.d/\*\.conf' /etc/ssh/sshd_config ||
  die "/etc/ssh/sshd_config does not include sshd_config.d/*.conf; harden sshd by hand"
cat >"$SSHD_DROPIN" <<'EOF'
# tg-reader: ops/server-setup.sh
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sshd -t || {
  rm -f "$SSHD_DROPIN"
  die "sshd config check failed; drop-in removed, nothing changed"
}
effective=$(sshd -T)
grep -qx 'passwordauthentication no' <<<"$effective" ||
  die "another sshd setting overrides PasswordAuthentication; check /etc/ssh/sshd_config*"
grep -qx 'permitrootlogin no' <<<"$effective" ||
  die "another sshd setting overrides PermitRootLogin; check /etc/ssh/sshd_config*"
systemctl reload ssh 2>/dev/null || systemctl restart ssh

echo
echo "Done. Keep this session open and check in a NEW terminal:"
echo "  ssh $USER_NAME@<server-ip>    then: sudo -n true && docker compose version"
echo "Root and password logins are now refused."
