#!/bin/bash
set -ex

KERNEL_VERSION=${1:-6.1}
ARCH=${2:-$(uname -m)}

if [ -z "$1" ]; then
    echo "Usage: $0 <kernel_version> [arch]"
    echo "Example: $0 6.1 x86_64"
    echo "Example: $0 6.1 aarch64"
    echo "Default arch: $(uname -m)"
    echo ""
    exit 1
fi

cd "$(dirname "$0")"

echo "Building static binary for $ARCH..."
rustup target add ${ARCH}-unknown-linux-musl 2>/dev/null || true

(cd .. && cargo build --release --target ${ARCH}-unknown-linux-musl --config target.${ARCH}-unknown-linux-musl.linker=\"${ARCH}-linux-gnu-ld\")

KERNEL_DIR="kernels/${KERNEL_VERSION}-${ARCH}"
if [ -d "$KERNEL_DIR/tar-install/boot" ]; then
    KERNEL_PATH=$(find "$KERNEL_DIR/tar-install/boot" -name "vmlinuz-*" -o -name "Image" -o -name "bzImage" 2>/dev/null | head -1)
elif [ -d "kernels/${KERNEL_VERSION}/tar-install/boot" ]; then
    KERNEL_PATH=$(find "kernels/${KERNEL_VERSION}/tar-install/boot" -name "vmlinuz-*" -o -name "Image" -o -name "bzImage" 2>/dev/null | head -1)
fi

if [ -z "$KERNEL_PATH" ] || [ ! -f "$KERNEL_PATH" ]; then
    echo "Error: Custom kernel not found for $ARCH"
    echo "Please build the kernel first using lvh for architecture $ARCH"
    exit 1
fi

echo "Using custom kernel with XFS/BTRFS ($ARCH): $KERNEL_PATH"

IMAGE_PATH="./images/kind_${KERNEL_VERSION}_${ARCH}.qcow2"
if [ ! -f "$IMAGE_PATH" ]; then
    echo "Pulling base image for $ARCH..."
    mkdir -p ./images
    lvh images pull quay.io/lvh-images/kind:${KERNEL_VERSION}-main --dir . --platform ${ARCH}
    mv "./images/kind_${KERNEL_VERSION}.qcow2" "$IMAGE_PATH" 2>/dev/null || true
fi

cleanup() {
    echo "Stopping VM..."
    pkill -f "qemu.*kind" 2>/dev/null || true
}
trap cleanup EXIT

echo "Starting VM with kernel $KERNEL_VERSION..."
HOST_MOUNT_PATH="$(cd .. && pwd)"
qemu_arch_arg=$ARCH
case "$ARCH" in
  aarch64) qemu_arch_arg=arm64 ;;
  x86_64)  qemu_arch_arg=amd64 ;;
esac
lvh run --image "$IMAGE_PATH" --kernel "$KERNEL_PATH" --host-mount "$HOST_MOUNT_PATH" --daemonize -p 2222:22 --cpu 2 --mem 8G --qemu-arch "$qemu_arch_arg"
echo "Waiting for SSH to be ready..."
for i in {1..30}; do
    if ssh -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=1 root@localhost true 2>/dev/null; then
        echo "SSH ready!"
        break
    fi
    sleep 1
done

echo "Running tests in VM..."
ssh -p 2222 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null root@localhost /bin/bash << 'EOF'
set -ex


mkdir -p /etc/docker
# our kernel was built without iptables, but since we don't need networking anyway, just disable
# it in the config
cat > /etc/docker/daemon.json << 'DOCKERCONFIG'
{
  "iptables": false,
  "ip-forward": false,
  "bridge": "none"
}
DOCKERCONFIG

if ! docker ps &> /dev/null; then
    echo "Starting docker..."
    systemctl start docker
    sleep 3

    if ! docker ps &> /dev/null; then
        echo "Docker failed to start, checking logs..."
        journalctl -u docker -n 20 --no-pager
    fi
fi

apt-get update -qq
apt-get install -y -qq build-essential
cd /tmp
# for some reason vmtouch wasn't available in apt in the base lvh image, fetch from source instead TODO fix it
# as it's a bit ugly
wget -q https://github.com/hoytech/vmtouch/archive/refs/tags/v1.3.1.tar.gz
tar xzf v1.3.1.tar.gz
cd vmtouch-1.3.1 && make && cp vmtouch /usr/local/bin/

cp /host/target/x86_64-unknown-linux-musl/release/ioflame /usr/local/bin/ioflame
chmod +x /usr/local/bin/ioflame

cd /tmp
wget -q https://bootstrap.pypa.io/get-pip.py
TMPDIR=/tmp python3 get-pip.py --no-warn-script-location --break-system-packages

cd /host/tests
TMPDIR=/tmp pip install --target /tmp/python-packages -q -r requirements.txt
export PYTHONPATH=/tmp/python-packages:$PYTHONPATH

echo "Running pytest..."
set +e
RC=0
for fs in ext4 xfs btrfs; do
    echo "===Running pytest ($fs)==="
    IOFLAME_TEST_FS=$fs python3 -u -m pytest -vv --color=no --tb=short test_read.py test_write.py test_mmap.py test_container.py
    FS_RC=$?
    echo "===Pytest ($fs) exit code: $FS_RC==="
    if [ $FS_RC -ne 0 ]; then
        RC=$FS_RC
    fi
done
exit $RC
EOF

