#!/usr/bin/env bash
# Back up Homebox's data volume to the USB disk.
#
#   ./backup.sh /media/<user>/<usb-disk>/homebox-backups
#
# Homebox is stopped while the volume is copied, so its SQLite database and
# write-ahead log are consistent, and started again afterwards -- from a
# trap, so it comes back even if the copy fails. Archives older than 30 days
# are deleted. README.md has the cron line and the restore procedure.
set -euo pipefail

usage() {
    echo "usage: $0 BACKUP_DIR   (a directory on the mounted USB disk)" >&2
    exit 2
}

[[ $# -eq 1 ]] || usage
backup_dir=$1

# Refuse to write to the root disk. An unmounted USB disk leaves its mount
# point behind as an empty directory there, and backups that silently land
# on the same disk as the data protect nothing.
if [[ ! -d "$backup_dir" ]]; then
    echo "error: $backup_dir is not a directory" >&2
    exit 1
fi
mount=$(findmnt -n -o TARGET -T "$backup_dir")
if [[ "$mount" == "/" ]]; then
    echo "error: $backup_dir is on the root filesystem, not a mounted disk" >&2
    exit 1
fi
backup_dir=$(cd "$backup_dir" && pwd)

cd "$(dirname "$0")"

volume=$(docker volume ls -q \
    --filter label=com.docker.compose.project=homebox \
    --filter label=com.docker.compose.volume=homebox-data)
if [[ -z "$volume" ]]; then
    echo "error: Homebox's data volume was not found; is the stack deployed?" >&2
    exit 1
fi

name="homebox-$(date +%Y%m%d-%H%M%S).tgz"
partial="$backup_dir/$name.partial"

restart() {
    rm -f "$partial"
    docker compose start homebox >/dev/null
}
trap restart EXIT

docker compose stop homebox >/dev/null
docker run --rm \
    -v "$volume":/data:ro \
    -v "$backup_dir":/backup \
    alpine:3 tar czf "/backup/$name.partial" -C /data .
mv "$partial" "$backup_dir/$name"
echo "backed up to $backup_dir/$name"

find "$backup_dir" -maxdepth 1 -name 'homebox-*.tgz' -mtime +30 -delete
