#!/bin/bash
set -e

if [ "$#" -ne 1 ]; then
    echo "Usage: $0 <filesystem_type>"
    echo "Supported types: ext4, xfs, btrfs, all"
    exit 1
fi

FS_TYPE="$1"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FS_IMAGES_DIR="$SCRIPT_DIR/fs_images"

if [ "$FS_TYPE" = "all" ]; then
    echo "Creating images for all filesystems..."
    for fs in ext4 xfs btrfs; do
        echo ""
        echo "==================================="
        echo "Creating $fs filesystem image"
        echo "==================================="
        "$0" "$fs"
    done
    echo ""
    echo "All filesystem images created successfully!"
    exit 0
fi

IMAGE_PATH="$FS_IMAGES_DIR/${FS_TYPE}.img"

case "$FS_TYPE" in
    ext4|xfs|btrfs)
        ;;
    *)
        echo "Error: Unsupported filesystem type: $FS_TYPE"
        echo "Supported types: ext4, xfs, btrfs, all"
        exit 1
        ;;
esac

mkdir -p "$FS_IMAGES_DIR"

echo "Creating 3GB image file..."
dd if=/dev/zero of="$IMAGE_PATH" bs=1M count=3072 status=progress

echo "Setting up loop device..."
LOOP_DEV=$(losetup -f --show "$IMAGE_PATH")

echo "Formatting with $FS_TYPE..."
mkfs."$FS_TYPE" "$LOOP_DEV"

TEMP_MOUNT=$(mktemp -d)
echo "Mounting at $TEMP_MOUNT..."
if [ "$FS_TYPE" = "btrfs" ]; then
    # Disable inline data for btrfs to ensure all file data goes through submit_bio.
    # Inline data in btrfs is stored directly in metadata B-tree leaf nodes and is
    # read via read_extent_buffer() (memory copy from cached metadata), not through
    # submit_bio(), making it invisible to our eBPF I/O tracing. By setting max_inline=0,
    # we ensure all file data, even tiny files, goes through the normal data I/O path.
    mount -o max_inline=0 "$LOOP_DEV" "$TEMP_MOUNT"
else
    mount "$LOOP_DEV" "$TEMP_MOUNT"
fi

echo "Creating directory structure..."
mkdir -p "$TEMP_MOUNT/data1" "$TEMP_MOUNT/data2"

create_files() {
    local dir="$1"

    echo "Creating $dir/1b..."
    dd if=/dev/zero of="$dir/1b" bs=1 count=1 status=none

    echo "Creating $dir/1kb..."
    dd if=/dev/zero of="$dir/1kb" bs=1K count=1 status=none

    echo "Creating $dir/1mb..."
    dd if=/dev/zero of="$dir/1mb" bs=1M count=1 status=none

    echo "Creating $dir/1gb..."
    dd if=/dev/random of="$dir/1gb" bs=1G count=1 status=none
   
    echo "Creating $dir/64mb_truncated..."
    truncate -s 63M "$dir/64mb_truncated"
    dd if=/dev/zero bs=1M count=1 of="$dir/64mb_truncated" seek=64 status=none
    echo "Creating $dir/1kb_symlink..."
    ln -s 1kb "$dir/1kb_symlink"
    echo "Creating $dir/1kb_hardlink..."
    ln "$dir/1kb" "$dir/1kb_hardlink"

    chmod 644 "$dir"/{1b,1kb,1mb,1gb,64mb_truncated,1kb_symlink,1kb_hardlink}
}

create_files "$TEMP_MOUNT/data1"
create_files "$TEMP_MOUNT/data2"

echo "Syncing and unmounting..."
sync
umount "$TEMP_MOUNT"
rmdir "$TEMP_MOUNT"

echo "Detaching loop device..."
losetup -d "$LOOP_DEV"

echo "Successfully created $IMAGE_PATH"
