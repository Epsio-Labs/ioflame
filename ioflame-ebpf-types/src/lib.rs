#![no_std]

mod bindings {
    include!(concat!(env!("OUT_DIR"), "/ioflame_bindings.rs"));
}

pub use bindings::*;

use aya::Pod;

unsafe impl Pod for inode_key {}
unsafe impl Pod for inode_io_stats {}
unsafe impl Pod for fd_install_event {}

pub type InodeKey = inode_key;
pub type InodeIOStats = inode_io_stats;
pub type FdInstallEvent = fd_install_event;
