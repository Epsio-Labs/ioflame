#ifndef __VMLINUX_MIN_H__
#define __VMLINUX_MIN_H__

#ifndef BPF_NO_PRESERVE_ACCESS_INDEX
#pragma clang attribute push(__attribute__((preserve_access_index)), \
                             apply_to = record)
#endif

// A minimal vmlinux, containing only the types and fields we actually need, since compiling the huge vmlinux.h from btf dump
// takes forever
typedef unsigned char __u8;
typedef unsigned short __u16;
typedef unsigned int __u32;
typedef unsigned long long __u64;
typedef signed char __s8;
typedef signed short __s16;
typedef signed int __s32;
typedef signed long long __s64;

typedef __u8 u8;
typedef __u16 u16;
typedef __u32 u32;
typedef __u64 u64;
typedef __u16 __be16;
typedef __u32 __be32;
typedef __u32 __wsum;
typedef __u64 size_t;

enum bpf_map_type {
  BPF_MAP_TYPE_HASH = 1,
  BPF_MAP_TYPE_PERCPU_HASH = 5,
  BPF_MAP_TYPE_RINGBUF = 27,
};

enum { BPF_NOEXIST = 1 };

struct qstr {
  const unsigned char *name;
};

struct dentry {
  struct qstr d_name;
};

struct path {
  struct dentry *dentry;
};

struct inode;
struct address_space;

struct file {
  struct inode *f_inode;
  struct path f_path;
};

#define FS_REQUIRES_DEV 1
struct file_system_type {
  int fs_flags;
};

struct super_block {
  __u32 s_dev;
  struct file_system_type *s_type;
};

struct inode {
  __u16 i_mode;
  struct super_block *i_sb;
  long unsigned int i_ino;
  __u32 i_generation;
};

struct address_space {
  struct inode *host;
};

// iomap direct I/O flags
#define IOMAP_DIO_WRITE (1U << 30)
#define IOCB_WRITE (1 << 18)
struct iomap_dio {
  struct kiocb *iocb;
  __u32 flags;
};

struct kiocb {
  struct file *ki_filp;
  unsigned int ki_flags;
};

struct iomap_iter;

struct page {
  union {
    struct address_space *mapping;
    unsigned long compound_head;
  };
};

struct bio_vec {
  struct page *bv_page;
};

struct bvec_iter {
  unsigned int bi_size;
};

#define REQ_OP_MASK 0xFF
#define REQ_OP_WRITE 1
struct bio {
  struct bio *bi_next;
  unsigned int bi_opf;
  struct bvec_iter bi_iter;
  struct bio_vec *bi_io_vec;
};

#ifndef BPF_NO_PRESERVE_ACCESS_INDEX
#pragma clang attribute pop
#endif

#endif
