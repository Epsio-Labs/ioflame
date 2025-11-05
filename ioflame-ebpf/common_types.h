#ifndef IOFLAME_TYPES_H
#define IOFLAME_TYPES_H
#include "vmlinux.h"

// This isn't the kernel convention, but rust bindgen requires the type to be
// named precisely "uint<size>_t" for it to generate the appropriate rust
// "u<size>" instead of the c long long type from std raw. So we declare our
// types as such instead of the kernel "__u<size>" convention. We also can't
// include stdint.h in an eBPF environment, so we define these types ourselves.

typedef __u64 uint64_t;
typedef __u32 uint32_t;
typedef __u16 uint16_t;
typedef __u8 uint8_t;

struct inode_key {
  uint64_t dev;
  uint64_t ino;
  uint32_t generation;
} __attribute__((packed));

struct inode_io_stats {
  uint64_t read_bytes;
  uint64_t written_bytes;
};

struct fd_install_event {
  struct inode_key inode;
  uint32_t pid;
  uint32_t fd;
  uint8_t filename[255];
};

#define IOMAP_DIO_WRITE (1U << 30)

#endif  // IOFLAME_TYPES_H
