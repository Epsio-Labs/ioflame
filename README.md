# ioflame

ioflame is an eBPF based I/O tracker which tracks *all* read and write I/O operations that **actually hit disk**, producing flamegraphs of bytes read and written to each file as a result, grouped by directory hierarchy.

Example output after `cat`ting a few files not resident in the page cache:

![Example](./assets/example_reads_flamegraph.svg)

The emphasis is on tracking I/O that reaches the disk and attributing it to files, so operations that are satisfied from the page cache are by design not tracked. The main use case for ioflame is for debugging cases of high wait%, showing which files are causing the most disk I/O and not just showing the most read/written files in general, as some of these can be cached.

Buffered file I/O, I/O resulting from mmap shared access, and direct I/O are all tracked, since the
I/O tracking eBPF probes are attached either to the [block layer](https://docs.kernel.org/block/index.html) or [iomap](https://docs.kernel.org/filesystems/iomap/index.html) in the kernel, so all types of I/O on files are traced.

## Requirements
- Linux kernel version 5.15 or newer
- Any filesystem should work (ext4, XFS, and btrfs have been tested)
- Must run as root (for loading eBPF programs)

## Installation
Prebuilt static binaries for x86 and ARM are available on the [releases page](https://github.com/Epsio-Labs/ioflame/releases). 
Alternatively, you can build from source. Rust is required, along with clang and llvm-strip for building the eBPF component. To build, run:

```bash
git clone https://github.com/Epsio-Labs/ioflame
cd ioflame
cargo build --release
```

## Usage
Running `sudo ioflame` without arguments will load the eBPF programs and start tracing I/O. On Ctrl-C, two flamegraphs will be produced in the current directory, `reads_flamegraph.svg` and `writes_flamegraph.svg`, each containing the bytes read and written to files respectively. The root of the flamegraph will be `/`, with each directory level as a separate "stack frame", see the reads flamegraph example
above. 
You can specify different paths for the flame graphs using the `--read-output` and `--write-output` arguments.

If you want to use another tool to display flamegraphs instead of viewing SVGs, you can output the folded format instead:
```bash
sudo ioflame --format folded
```
so that the output files will be in folded stack format. In that case, the output files will be named `reads.folded` and `writes.folded` by default.

Another useful argument is `--compact <threshold>`. If e.g. thousands of different files are read in the same directory, the visualization can get hard to follow. With `--compact N`, if more than N files in a directory are read, then all files in the same directory are grouped together as a single entry named `(many-files)`.
So for example, running:
```bash
sudo ioflame --compact 1024
```
and then reading >1024 different files in `/data` will show a single entry `/data/(many-files)`, with the total bytes read/written from all files in that directory.


## Limitations
- The path of the file accessed is resolved in userspace via `/proc/<pid>/fd/<fd>`, after the file
  is opened or mapped. This means that files that were opened before running `ioflame`, even though
  they were accessed during the run, will not be shown in the result. 
  Instead they will be accounted for under a magic `/(missed-path)` path. 
  
  This also means that accesses in short lived processes could be missed, if the process terminates fast enough, before we could resolve `/proc/<pid>/fd/<fd>`.
  This problem could be addressed by resolving path components in eBPF, but this hasn't been done yet.

- For similar reasons as the above, io_uring descriptorless files aren't supported and won't have
  their path resolved.

- To keep a low memory footprint, the eBPF maps used to track inode read/write statistics have a  size of 10K entries per CPU by default. If more unique files are accessed than this limit on a single CPU, accesses to new files won't be tracked.\
The default limit should be enough, but it can be increased with the `--max-entries-per-cpu` argument if needed, e.g.:
  ```bash
  sudo ioflame --max-entries-per-cpu 100000
  ```

## License
The userspace component is licensed under the Apache license version 2.0. The eBPF component is dual licensed under the MIT and GPL 2.0 licenses.
