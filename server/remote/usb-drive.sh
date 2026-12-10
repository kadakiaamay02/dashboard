#!/bin/bash
# Runs ON the web Pi (streamed by the dashboard): the USB drive that holds the nightly backups.
#   usb-drive.sh list              USB drives and their partitions, as one JSON line (never the system disk)
#   usb-drive.sh status            whether the backup drive is mounted, and how full it is, as one JSON line
#   usb-drive.sh use <uuid>        mount that partition at /mnt/pi-backups now and at every boot (nofail)
#   usb-drive.sh format <path>     ERASE that USB partition (or disk) as ext4 labelled pi-backups, then use it
set -uo pipefail
MNT=/mnt/pi-backups
say() { echo "==> $*" >&2; }
die() { echo "✗ $*" >&2; exit 1; }
sudo -n true 2>/dev/null || die "This user needs passwordless sudo."

# The system's own disk (whatever / and /boot live on) is never offered, even when it's a USB SSD.
sys_disks() {
    for m in / /boot /boot/firmware; do
        src=$(findmnt -no SOURCE "$m" 2>/dev/null) || continue
        pk=$(lsblk -no PKNAME "$src" 2>/dev/null | head -1)
        echo "${pk:-$(basename "$src")}"
    done | sort -u
}

case "${1:-}" in
list)
    python3 - "$(sys_disks | paste -sd,)" <<'PY'
import json, subprocess, sys
skip = set(filter(None, sys.argv[1].split(",")))
tree = json.loads(subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,SIZE,TYPE,TRAN,RM,FSTYPE,LABEL,UUID,MOUNTPOINT,MODEL,VENDOR"],
                                 capture_output=True, text=True).stdout or '{"blockdevices":[]}')
out = []
for d in tree.get("blockdevices", []):
    if d.get("type") != "disk" or d.get("tran") != "usb" or d["name"] in skip:
        continue
    parts = [c for c in d.get("children") or [] if c.get("type") == "part"] or [d]   # no partitions: the disk itself
    for p in parts:
        out.append({"path": p["path"], "disk": d["path"], "size": int(p.get("size") or 0),
                    "model": " ".join(filter(None, [(d.get("vendor") or "").strip(), (d.get("model") or "").strip()])) or "USB drive",
                    "fstype": p.get("fstype"), "label": p.get("label"), "uuid": p.get("uuid"), "mountpoint": p.get("mountpoint")})
print(json.dumps({"drives": out}))
PY
    ;;
status)
    python3 - "$MNT" <<'PY'
import json, os, shutil, subprocess, sys
mnt = sys.argv[1]
r = {"mount": mnt, "mounted": os.path.ismount(mnt)}
if r["mounted"]:
    u = shutil.disk_usage(mnt)
    r.update(total=u.total, free=u.free)
    src = subprocess.run(["findmnt", "-no", "SOURCE,FSTYPE,LABEL", mnt], capture_output=True, text=True).stdout.split()
    r.update(device=src[0] if src else None, fstype=src[1] if len(src) > 1 else None, label=src[2] if len(src) > 2 else None)
    r["writable"] = os.access(mnt, os.W_OK)
with open("/etc/fstab") as f:
    r["in_fstab"] = any(l.split()[1:2] == [mnt] for l in f if l.strip() and not l.startswith("#"))
print(json.dumps(r))
PY
    ;;
use)
    uuid="${2:-}"
    [[ "$uuid" =~ ^[A-Za-z0-9-]{4,64}$ ]] || die "That isn't a partition id."
    dev=$(sudo -n blkid -U "$uuid" 2>/dev/null) || die "No partition with that id is plugged in."
    disk=$(lsblk -no PKNAME "$dev" | head -1); disk=${disk:-$(basename "$dev")}
    sys_disks | grep -qx "$disk" && die "That's the system's own disk."
    fstype=$(lsblk -no FSTYPE "$dev" 2>/dev/null)
    [ -n "$fstype" ] || fstype=$(sudo -n blkid -s TYPE -o value "$dev" 2>/dev/null)    # lsblk needs udev; blkid reads the disk
    case "$fstype" in
        ext4|ext3|ext2) opts="defaults,nofail,noatime,x-systemd.device-timeout=10s"; pass=2 ;;
        exfat|vfat)     opts="defaults,nofail,noatime,uid=$(id -u),gid=$(id -g),umask=077,x-systemd.device-timeout=10s"; pass=0 ;;
        "")             die "It has no file system yet. Format it first." ;;
        *)              die "It's formatted as $fstype, which the backups can't use. Format it (ext4) first." ;;
    esac
    # the desktop may have mounted it under /media already: one place only
    for m in $(lsblk -no MOUNTPOINT "$dev"); do [ "$m" != "$MNT" ] && { say "Unmounting it from $m"; sudo -n umount "$m" || die "Couldn't unmount it from $m (something is using it)."; }; done
    say "Mounting it at $MNT, now and at every boot"
    sudo -n mkdir -p "$MNT"
    sudo -n cp /etc/fstab "/etc/fstab.before-pi-backups" 2>/dev/null
    { grep -v "[[:space:]]${MNT}[[:space:]]" /etc/fstab; echo "UUID=$uuid $MNT $fstype $opts 0 $pass"; } | sudo -n tee /etc/fstab.new >/dev/null
    sudo -n mv /etc/fstab.new /etc/fstab
    sudo -n systemctl daemon-reload 2>/dev/null
    mountpoint -q "$MNT" && sudo -n umount "$MNT"
    sudo -n mount "$MNT" || { sudo -n cp /etc/fstab.before-pi-backups /etc/fstab; die "Mounting failed. /etc/fstab was put back."; }
    case "$fstype" in ext*) sudo -n chown "$(id -u):$(id -g)" "$MNT"; sudo -n chmod 700 "$MNT" ;; esac
    touch "$MNT/.write-test" 2>/dev/null && rm -f "$MNT/.write-test" || die "Mounted, but this user can't write to it."
    say "✓ Ready: $(df -h --output=avail "$MNT" | tail -1 | tr -d ' ') free"
    ;;
format)
    dev="${2:-}"
    [[ "$dev" =~ ^/dev/(sd[a-z]+[0-9]*|nvme[0-9]+n[0-9]+(p[0-9]+)?)$ ]] || die "That isn't a USB drive's name."
    [ -b "$dev" ] || die "$dev isn't plugged in."
    disk=$(lsblk -no PKNAME "$dev" | head -1); disk=${disk:-$(basename "$dev")}
    sys_disks | grep -qx "$disk" && die "That's the system's own disk. Refusing."
    [ "$(lsblk -dno TRAN "/dev/$disk")" = usb ] || die "$dev isn't on USB. Refusing."
    for m in $(lsblk -no MOUNTPOINT "$dev"); do sudo -n umount "$m" 2>/dev/null; done
    lsblk -no MOUNTPOINT "$dev" | grep -q . && die "Something is still using it. Unplug it and plug it back in, then try again."
    command -v mkfs.ext4 >/dev/null || die "mkfs.ext4 is missing (e2fsprogs)."
    say "Erasing $dev and formatting it as ext4 (label pi-backups)"
    sudo -n wipefs -a "$dev" >/dev/null 2>&1
    sudo -n mkfs.ext4 -F -q -L pi-backups -m 0 "$dev" || die "Formatting failed."
    sudo -n udevadm settle 2>/dev/null; sleep 1
    uuid=$(sudo -n blkid -s UUID -o value "$dev") || die "Couldn't read the new partition id."
    exec bash "$0" use "$uuid"
    ;;
*)
    die "usage: usb-drive.sh list|status|use <uuid>|format <path>" ;;
esac
