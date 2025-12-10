#include "common_types.h"
#include "vmlinux.h"
#include <asm-generic/errno-base.h>
#include <asm-generic/posix_types.h>
#include <bpf/bpf_core_read.h>
#include <bpf/bpf_helpers.h>
#include <bpf/bpf_tracing.h>
#include <linux/errno.h>
#include <stdbool.h>

#define S_IFMT 00170000
#define S_IFREG 0100000

struct {
  __uint(type, BPF_MAP_TYPE_PERCPU_HASH);
  __uint(max_entries, 1000000);
  __type(key, struct inode_key);
  __type(value, struct inode_io_stats);
} INODE_STATS SEC(".maps");

struct {
  __uint(type, BPF_MAP_TYPE_RINGBUF);
  __uint(max_entries, 256 * 1024);
} FD_INSTALL_EVENTS SEC(".maps");

bool is_regular_file_inode(struct inode *inode) {
  __u16 i_mode = BPF_CORE_READ(inode, i_mode);
  if ((i_mode & S_IFMT) != S_IFREG) return false;

  struct file_system_type *type = BPF_CORE_READ(inode, i_sb, s_type);
  if (!type)
    // Be on the safe side
    return true;
  return BPF_CORE_READ(type, fs_flags) & FS_REQUIRES_DEV;
}

static int extract_inode_key(struct inode *inode, struct inode_key *key) {
  if (!inode) return -1;

  key->ino = BPF_CORE_READ(inode, i_ino);
  key->generation = BPF_CORE_READ(inode, i_generation);
  key->dev = BPF_CORE_READ(inode, i_sb, s_dev);
  return 0;
}

static int extract_inode_key_from_file(struct file *file,
                                       struct inode_key *key) {
  if (!file) return -1;

  struct inode *inode = BPF_CORE_READ(file, f_inode);
  return extract_inode_key(inode, key);
}

static void update_inode_bytes(struct inode_key *key, __u64 read_bytes,
                               __u64 write_bytes) {
  struct inode_io_stats *stats = bpf_map_lookup_elem(&INODE_STATS, key);
  if (stats) {
    __sync_fetch_and_add(&stats->read_bytes, read_bytes);
    __sync_fetch_and_add(&stats->written_bytes, write_bytes);
  } else {
    struct inode_io_stats new_stats = {.read_bytes = read_bytes,
                                       .written_bytes = write_bytes};
    long ret = bpf_map_update_elem(&INODE_STATS, key, &new_stats, BPF_NOEXIST);
    if (ret == -EEXIST) {
      // There was a possible race here which this solves: if 2 threads enter
      // `update_inode_bytes`, with a non existing inode, both can create the
      // empty map element with their own read_bytes and written_bytes, thus
      // missing a read or a write. But since bpf_map_update_elem is atomic,
      // only one will enter the eexist flow, meaning the second thread had
      // initialized the map and we need to increment.
      stats = bpf_map_lookup_elem(&INODE_STATS, key);
      if (stats) {
        __sync_fetch_and_add(&stats->read_bytes, read_bytes);
        __sync_fetch_and_add(&stats->written_bytes, write_bytes);
      }
    }
  }
}

static void track_new_file(struct file *file, unsigned int fd) {
  __u64 pid_tgid = bpf_get_current_pid_tgid();
  __u32 pid = pid_tgid >> 32;

  struct inode *inode = BPF_CORE_READ(file, f_inode);
  if (!inode) return;

  struct inode_key key;
  if (!is_regular_file_inode(inode) || extract_inode_key(inode, &key) < 0)
    return;

  struct qstr name_str = BPF_CORE_READ(file, f_path.dentry, d_name);
  const unsigned char *filename;
  if (bpf_core_read(&filename, sizeof(filename), &name_str.name)) return;

  struct fd_install_event *event =
      bpf_ringbuf_reserve(&FD_INSTALL_EVENTS, sizeof(*event), 0);
  if (!event) return;

  event->inode = key;
  event->pid = pid;
  event->fd = fd;
  // See https://nakryiko.com/posts/bpf-core-reference-guide/#bpf-core-read-str
  // for why we need to read strings like that
  __builtin_memset(event->filename, 0, sizeof(event->filename));
  u32 len = name_str.len;
  if (len < sizeof(event->filename)) {
    bpf_probe_read_kernel_str(&event->filename, len, filename);
  }
  bpf_ringbuf_submit(event, 0);
}

// There are 2 main places in the kernel which "install" new files:
// track_fd_install and do_dup2. io_uring fixed files also does something but we
// don't support that at the moment

static __always_inline int track_fd_install(unsigned int fd,
                                            struct file *file) {
  track_new_file(file, fd);
  return 0;
}

SEC("fentry/fd_install")
int BPF_PROG(track_fd_install_fentry, unsigned int fd, struct file *file) {
  return track_fd_install(fd, file);
}

SEC("kprobe/fd_install")
int BPF_KPROBE(track_fd_install_kprobe, unsigned int fd, struct file *file) {
  return track_fd_install(fd, file);
}

static __always_inline int track_do_dup2(void *files, struct file *file,
                                         unsigned int fd, unsigned int flags) {
  track_new_file(file, fd);
  return 0;
}

SEC("fentry/do_dup2")
int BPF_PROG(track_do_dup2_fentry, void *files, struct file *file,
             unsigned int fd, unsigned int flags) {
  return track_do_dup2(files, file, fd, flags);
}

SEC("kprobe/do_dup2")
int BPF_KPROBE(track_do_dup2_kprobe, void *files, struct file *file,
               unsigned int fd, unsigned int flags) {
  return track_do_dup2(files, file, fd, flags);
}

// Called by the iomap code for dio. Same signature from 5.15 onwards. We need
// this extra probe since sadly the bio struct in submit_bio doesn't allow us to
// easily get the inode. It *is* easy for ext4 and xfs, but not for btrfs which
// does its own thing. So to avoid per FS logic in the eBPF code we opted for
// another probe, filtering out dio in submit_bio below so we don't double count
static __always_inline int track_iomap_dio_submit_bio(
    const struct iomap_iter *iter, struct iomap_dio *dio, struct bio *bio,
    long long pos) {
  if (!dio || !bio) return 0;

  struct file *file = BPF_CORE_READ(dio, iocb, ki_filp);
  struct inode_key key;
  if (extract_inode_key_from_file(file, &key) < 0) return 0;

  __u32 dio_flags = BPF_CORE_READ(dio, flags);
  bool is_write = (dio_flags & IOMAP_DIO_WRITE) != 0;

  __u64 bytes = BPF_CORE_READ(bio, bi_iter.bi_size);
  if (is_write) {
    update_inode_bytes(&key, 0, bytes);
  } else {
    update_inode_bytes(&key, bytes, 0);
  }

  return 0;
}

// We need to have 2 variants, both fentry and kprobe, for old(<6.2) ARM64
// kernels which don't have fentry with arguments. So this double definition
// repeats for all probes
SEC("fentry/iomap_dio_submit_bio")
int BPF_PROG(track_iomap_dio_submit_bio_fentry, const struct iomap_iter *iter,
             struct iomap_dio *dio, struct bio *bio, long long pos) {
  return track_iomap_dio_submit_bio(iter, dio, bio, pos);
}

SEC("kprobe/iomap_dio_submit_bio")
int BPF_KPROBE(track_iomap_dio_submit_bio_kprobe, const struct iomap_iter *iter,
               struct iomap_dio *dio, struct bio *bio, long long pos) {
  return track_iomap_dio_submit_bio(iter, dio, bio, pos);
}

static __always_inline int track_submit_bio(struct bio *bio) {
  struct page *page = BPF_CORE_READ(bio, bi_io_vec, bv_page);
  // Some FSes support large folios, currently xfs and probably sometime
  // in 6.17, ext4. This means that we might not necessarily have the head page
  // here, but instead a page from the middle of the folio. This matters since
  // this doesn't have the address_space that we need to get the inode(it is a
  // union, see struct page definition in linux/mm_types.h). Luckily we have an
  // easy way to detect that and get to the head page - we use PageCompound
  // logic (check last bit of page) to see if its compound, and subtract 1 to
  // get to the head based on _compound_head logic.
  unsigned long compound_head = BPF_CORE_READ(page, compound_head);
  struct page *head_page = page;

  // See `PageCompund` in
  if (compound_head & 1) {
    // This is a tail page - get the head page by masking off bit 0
    head_page = (struct page *)(compound_head - 1);
  }

  struct address_space *mapping = BPF_CORE_READ(head_page, mapping);
  // To detect if we have a read into a user space page, i.e a buffered read, as
  // opposed to direct i/o reads or other FS metadata read which we don't care
  // about, we check if the mapping is anonymous, based on the logic of
  // folio_test_anon. If its anonymous, we know it must be a read into a kernel
  // buffer or directly to a userspace buffer which means direct i/o. If it's
  // not anonymous, then it is by definition backed by an inode which we can
  // account for
  if (!mapping || ((unsigned long)mapping & 0x1)) {
    return 0;
  }
  struct inode *inode = BPF_CORE_READ(mapping, host);
  if (!inode) {
    return 0;
  }

  struct inode_key key;
  if (extract_inode_key(inode, &key) < 0) {
    return 0;
  }
  __u64 bytes = BPF_CORE_READ(bio, bi_iter.bi_size);

  unsigned int bi_opf = BPF_CORE_READ(bio, bi_opf);
  if ((bi_opf & REQ_OP_MASK) == REQ_OP_WRITE) {
    update_inode_bytes(&key, 0, bytes);
  } else {
    update_inode_bytes(&key, bytes, 0);
  }

  return 0;
}

SEC("fentry/submit_bio")
int BPF_PROG(track_submit_bio_fentry, struct bio *bio) {
  return track_submit_bio(bio);
}

SEC("kprobe/submit_bio")
int BPF_KPROBE(track_submit_bio_kprobe, struct bio *bio) {
  return track_submit_bio(bio);
}

char LICENSE[] SEC("license") = "Dual MIT/GPL";
