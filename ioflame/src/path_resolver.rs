use ioflame_ebpf_types::inode_key as InodeKey;
use std::os::fd::AsRawFd;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};

pub fn get_file_generation(path: &Path) -> Option<u32> {
    let file = std::fs::File::open(path).ok()?;
    let fd = file.as_raw_fd();
    let mut generation = 0;

    let result = unsafe { libc::ioctl(fd, libc::FS_IOC_GETVERSION, &mut generation) };
    if result < 0 { None } else { Some(generation) }
}

fn dev_major(dev: u64) -> u32 {
    (dev >> 20) as u32
}

pub fn decode_dev(encoded: u64) -> u64 {
    let encoded = encoded as u32;
    let major = ((encoded >> 8) & 0xfff) as u64;
    let minor = ((encoded & 0xff) as u64) | (((encoded as u64) >> 12) & 0xfffff00);
    (major << 20) | minor
}

pub fn resolve_fd_path(inode: &InodeKey, pid: u32, fd: u32) -> Option<PathBuf> {
    let proc_fd_path = format!("/proc/{}/fd/{}", pid, fd);

    let inode_dev = inode.dev;
    let inode_ino = inode.ino;
    let inode_gen = inode.generation;
    let symlink_path = match std::fs::read_link(&proc_fd_path) {
        Ok(path) => path,
        Err(_) => {
            log::trace!(
                "Failed to resolve path for inode(dev={}, ino={}, gen={}): /proc/{}/fd/{} not found",
                inode_dev,
                inode_ino,
                inode_gen,
                pid,
                fd
            );
            return None;
        }
    };
    let proc_root_path = format!("/proc/{}/root{}", pid, symlink_path.display());
    let metadata = std::fs::metadata(&proc_root_path).ok()?;
    let file_inode = metadata.ino();
    let file_dev = decode_dev(metadata.dev());
    let file_gen = get_file_generation(std::path::Path::new(&proc_root_path));

    // btrfs has a quirk: the device number returned from stat is not the same one as we
    // have in the kernel(btrfs has subvolumes and returns a different device per inode according
    // to the subvolume). btrfs also uses 0 for the dev major, so in case we both are 0 we assume
    // this is btrfs and check only that.
    let devices_match =
        (dev_major(file_dev) == 0 && dev_major(inode_dev) == 0) || file_dev == inode_dev;
    let generation_match = file_gen.map_or(true, |g| g == inode_gen);

    if file_inode == inode_ino && devices_match && generation_match {
        log::trace!(
            "Successfully resolved path: inode(dev={}, ino={}, gen={}) -> {:?} (pid={}, fd={})",
            inode_dev,
            inode_ino,
            inode_gen,
            symlink_path,
            pid,
            fd
        );
        Some(symlink_path)
    } else {
        log::trace!(
            "Failed to resolve path: inode mismatch - ebpf(dev={}, ino={}, gen={}) vs fs(dev={}, ino={}, gen={:?}) for {:?} (pid={}, fd={})",
            inode_dev,
            inode_ino,
            inode_gen,
            file_dev,
            file_inode,
            file_gen,
            symlink_path,
            pid,
            fd
        );
        None
    }
}
