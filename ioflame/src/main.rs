mod flamegraph;
mod path_resolver;
mod tracker;

use aya::maps::{PerCpuHashMap, RingBuf};
use aya::programs::{FEntry, KProbe};
use aya::{Btf, Ebpf};
use clap::Parser;
use flamegraph::OutputFormat;
use ioflame_ebpf_types::{
    fd_install_event as FdInstallEvent, inode_io_stats as InodeIOStats, inode_key as InodeKey,
};
use log::Metadata;
use std::collections::HashMap;
use std::ffi::CStr;
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use tokio::io::Interest;
use tokio::io::unix::AsyncFd;
use tracker::DirTree;
use std::fs;
use path_resolver::{decode_dev, get_file_generation};
use std::os::unix::fs::MetadataExt;
use std::io::Error;

const CLEANUP_THRESHOLD: f32 = 0.8;

fn attach_program(ebpf: &mut aya::Ebpf, kernel_fn_name: &str, btf: &Btf) -> anyhow::Result<()> {
    let fentry_program: &mut FEntry = ebpf
        .program_mut(&format!("track_{}_fentry", kernel_fn_name))
        .unwrap()
        .try_into()?;
    match fentry_program
        .load(kernel_fn_name, btf)
        .and_then(|_| fentry_program.attach())
    {
        Ok(_) => {
            log::info!("Attached {} fentry program", kernel_fn_name);
            return Ok(());
        }
        Err(e) => {
            log::warn!(
                "fentry attach failed for {} with error {}. fentry might not be supported, trying kprobe",
                kernel_fn_name,
                e
            );
        }
    }

    let program: &mut KProbe = ebpf
        .program_mut(&format!("track_{}_kprobe", kernel_fn_name))
        .unwrap()
        .try_into()?;
    program.load()?;
    program.attach(kernel_fn_name, 0)?;
    log::info!("Attached {} kprobe program", kernel_fn_name);
    Ok(())
}

fn load_ebpf_programs(ebpf: &mut aya::Ebpf, btf: &Btf) -> anyhow::Result<()> {
    attach_program(ebpf, "submit_bio", btf)?;
    attach_program(ebpf, "iomap_dio_submit_bio", btf)?;
    attach_program(ebpf, "fd_install", btf)?;
    attach_program(ebpf, "do_dup2", btf)?;
    Ok(())
}

#[derive(Parser, Debug)]
#[command(author, version, about, long_about = None)]
struct Args {
    #[arg(long, value_name = "THRESHOLD")]
    compact: Option<usize>,

    #[arg(long, value_name = "EPSIO_PID")]
    epsio_pid: u64,

    #[arg(long, value_enum, default_value = "svg")]
    format: OutputFormat,

    // output JSON tree to stdout, used in tests / for debugging purposes
    #[arg(long)]
    json: bool,

    #[arg(long, default_value = "reads_flamegraph.svg")]
    #[arg(default_value_if("format", "folded", "reads.folded"))]
    read_output: String,

    #[arg(long, default_value = "writes_flamegraph.svg")]
    #[arg(default_value_if("format", "folded", "writes.folded"))]
    write_output: String,

    #[arg(
        long,
        default_value = "1000000",
        help = "Maximum entries in each per-CPU hash map for tracking inode read/write statistics"
    )]
    max_entries_per_cpu: u32,
}


fn add_inodes_off_all_running_processes(inode_to_path: Arc<RwLock<HashMap<InodeKey, PathBuf>>>, epsio_pid: u64) {
    let mut inode_to_path = inode_to_path.write().unwrap();

    log::info!("Adding inodes from all running processes to path cache");

    let entries = fs::read_dir(format!("/proc/{}/fdinfo", epsio_pid)).unwrap_or_else(|e| {
        println!("read_dir failed on Epsio PID ({epsio_pid}): {e}. Are you sure Epsio PID is still up?");
        std::process::exit(1);
    });

    for entry in entries {

        // log::info!("Reading fdinfo file:");
        let entry = entry.unwrap();
        let path = entry.path();
       

        if let Ok(content) = fs::read_to_string(&path) {
            // log::info!("  file has {} bytes", content.len());
            for line in content.lines() {
                if line.starts_with("ino:") {
                    if let Some(ino_str) = line.split_whitespace().nth(1) {
                        // log::info!("    found inode: {}", ino_str);
                        if let Ok(ino) = ino_str.parse::<u64>() {
                            let proc_fd_path = format!("/proc/{}/fd/{}", epsio_pid, entry.file_name().to_str().unwrap());
                            let link_path = std::fs::read_link(&proc_fd_path).unwrap();
                            let path_insideproc = format!("/proc/4120876/root{}", link_path.display());
                            // log::info!("Adding inode {} with path {:?}", ino, link_path);
                            // Try to resolve
                            match std::fs::metadata(&path_insideproc) {
                                Ok(metadata) => {
                                    let file_inode = metadata.ino();
                                    let file_dev = decode_dev(metadata.dev());
                                    let file_gen = get_file_generation(std::path::Path::new(&path_insideproc)).unwrap_or(0);
                                    
                                    inode_to_path.entry(InodeKey {
                                        dev: file_dev,
                                        ino: ino,
                                        generation: file_gen
                                    }).or_insert( link_path);
                                },
                                Err(e) => eprintln!("Error: {e}, could not get metadata for path {:?}", &link_path),
                            };
                        }
                    }
                }
            }
        }
    }
}


fn handle_fd_install_events(
    ebpf: &mut Ebpf,
    inode_to_path: Arc<RwLock<HashMap<InodeKey, PathBuf>>>,
    mut shutdown: tokio::sync::oneshot::Receiver<()>,
) -> anyhow::Result<tokio::task::JoinHandle<()>> {
    let map = ebpf.take_map("FD_INSTALL_EVENTS").unwrap();
    let fd_install_rb = RingBuf::try_from(map)?;
    Ok(tokio::spawn(async move {
        let mut async_fd = AsyncFd::with_interest(fd_install_rb, Interest::READABLE).unwrap();
        loop {
            tokio::select! {
                biased;
                _ = &mut shutdown => {
                    break;
                }
                Ok(mut guard) = async_fd.readable_mut() => {
                    let ring_buf = guard.get_inner_mut();
                    while let Some(item) = ring_buf.next() {
                        let event_bytes: &[u8] = &item;
                        if event_bytes.len() >= std::mem::size_of::<FdInstallEvent>() {
                            let event = unsafe {
                                std::ptr::read_unaligned(event_bytes.as_ptr() as *const FdInstallEvent)
                            };
                            if let Some(path) = path_resolver::resolve_fd_path(&event.inode, event.pid, event.fd) {
                                inode_to_path.write().unwrap().insert(event.inode, path);
                            } else {
                                let mut inode_to_path = inode_to_path.write().unwrap();
                                // Sometimes in a race, the file gets opened again for a short lived time. We ourselves can
                                // be the process causing that, as we open the file to read its generation number. This can
                                // cause us to delete a path which we already have cached. So only add an invalid path if
                                // it doesn't already exist
                                if inode_to_path.contains_key(&event.inode) {
                                    continue;
                                }
                                let i = event.inode.ino;
                                log::trace!("could not resolve path for inode(ino={:?}), filename: {}",
                                    i, CStr::from_bytes_until_nul(&event.filename)
                                        .unwrap()
                                        .to_str()
                                        .unwrap());
                                inode_to_path.insert(
                                    event.inode,
                                    PathBuf::from(format!(
                                        "/(missed-path)/{}",
                                        CStr::from_bytes_until_nul(&event.filename)
                                            .unwrap()
                                            .to_str()
                                            .unwrap()
                                            .to_string()
                                    )),
                                );
                            }
                        }
                    }
                    guard.clear_ready();
                }
            }
        }
        drop(async_fd);
    }))
}

fn setup_logger() {
    use env_logger::Env;
    let env = Env::default().filter_or("RUST_LOG", "info");
    env_logger::Builder::from_env(env).init();
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    setup_logger();
    let args = Args::parse();

    // aya generated this in the example, citing old kernels eBPF memory accounting using memlock. Didn't understand completely
    // the reasoning for this(we're probably far from the default limit anyway), but couldn't harm
    let rlim = libc::rlimit {
        rlim_cur: libc::RLIM_INFINITY,
        rlim_max: libc::RLIM_INFINITY,
    };
    let ret = unsafe { libc::setrlimit(libc::RLIMIT_MEMLOCK, &rlim) };
    if ret != 0 {
        log::warn!("remove limit on locked memory failed, ret is: {ret}");
    }

    let btf = Btf::from_sys_fs()?;

    let mut ebpf = aya::EbpfLoader::new()
        .set_max_entries("INODE_STATS", args.max_entries_per_cpu)
        .load(aya::include_bytes_aligned!(
            "../../ioflame-ebpf/ebpf_probes.o"
        ))?;

    load_ebpf_programs(&mut ebpf, &btf)?;

    let mut inode_stats: PerCpuHashMap<_, InodeKey, InodeIOStats> =
        PerCpuHashMap::try_from(ebpf.take_map("INODE_STATS").unwrap())?;

    log::info!("Successfully loaded and attached eBPF programs. Tracking file I/O statistics...");

    let inode_to_path = Arc::new(RwLock::new(HashMap::<InodeKey, PathBuf>::new()));
    let mut dir_tree = DirTree::new(args.compact);

    log::info!("Press Ctrl-C to exit");

    let (shutdown_tx, shutdown_rx) = tokio::sync::oneshot::channel();
    let event_handler = handle_fd_install_events(&mut ebpf, inode_to_path.clone(), shutdown_rx)?;

    let cleanup_threshold_count = (args.max_entries_per_cpu as f32 * CLEANUP_THRESHOLD) as usize;

    let mut cleanup_interval = tokio::time::interval(tokio::time::Duration::from_secs(10));

    loop {
        tokio::select! {
            _ = tokio::signal::ctrl_c() => {
                log::info!("Received Ctrl-C, syncing data and generating flamegraphs...");

                add_inodes_off_all_running_processes(inode_to_path.clone(), args.epsio_pid);

                let path_cache = inode_to_path.read().unwrap();
                match dir_tree.sync_and_cleanup(&mut inode_stats, &path_cache) {
                    Ok((count, cleanup_stats)) => {
                        log::info!("Final sync: {} entries, cleanup: {:?}", count, cleanup_stats);
                    }
                    Err(e) => {
                        log::error!("Error during final sync: {}", e);
                    }
                }
                drop(path_cache);
                if args.json {
                    match serde_json::to_string_pretty(dir_tree.root()) {
                        Ok(json) => println!("{}", json),
                        Err(e) => log::error!("Error generating JSON: {}", e),
                    }
                }
                if let Err(e) = flamegraph::generate_flamegraphs(
                    dir_tree.root(),
                    args.format,
                    &args.read_output,
                    &args.write_output,
                ) {
                    log::error!("Error generating flamegraphs: {}", e);
                } else {
                    log::info!("Generated flamegraphs with {} total entries", dir_tree.total_files);
                }
                break;
            }
            _ = cleanup_interval.tick() => {
                let entry_count = dir_tree.total_files;
                if entry_count > cleanup_threshold_count {
                    log::info!("Triggering cleanup (entries: {}/{})", entry_count, args.max_entries_per_cpu);

                    let path_cache = inode_to_path.read().unwrap();
                    match dir_tree.sync_and_cleanup(&mut inode_stats, &path_cache) {
                        Ok((count, stats)) => {
                            log::info!("Cleanup complete: {} entries, unresolved: {}",
                                count, stats.unresolved_removed);
                        }
                        Err(e) => {
                            log::error!("Error during cleanup: {}", e);
                        }
                    }
                    drop(path_cache);
                }
            }
        }
    }
    drop(inode_stats);
    let _ = shutdown_tx.send(());
    let _ = event_handler.await;
    drop(ebpf);
    Ok(())
}
