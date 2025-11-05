use aya::maps::{MapData, PerCpuHashMap};
use ioflame_ebpf_types::{InodeIOStats, InodeKey};
use serde::{Serialize, Serializer};
use std::path::Path;
use std::{collections::HashMap, path::PathBuf};

fn serialize_children<S>(map: &HashMap<String, DirNode>, serializer: S) -> Result<S::Ok, S::Error>
where
    S: Serializer,
{
    map.values().collect::<Vec<_>>().serialize(serializer)
}

#[derive(serde::Serialize)]
#[serde(untagged)]
pub enum DirNode {
    Directory {
        name: String,
        #[serde(flatten)]
        stats: InodeIOStats,
        #[serde(serialize_with = "serialize_children")]
        children: HashMap<String, DirNode>,
        #[serde(skip)]
        is_compacted: bool,
    },
    File {
        name: String,
        #[serde(flatten)]
        stats: InodeIOStats,
        #[serde(skip)]
        inode: InodeKey,
    },
}

impl DirNode {
    pub fn mut_stats(&mut self) -> &mut InodeIOStats {
        match self {
            DirNode::Directory { stats, .. } => stats,
            DirNode::File { stats, .. } => stats,
        }
    }
}
impl DirNode {
    fn new_directory(name: String) -> Self {
        Self::Directory {
            name,
            stats: InodeIOStats::default(),
            children: HashMap::new(),
            is_compacted: false,
        }
    }
}

pub struct DirTree {
    root: DirNode,
    compact_threshold: Option<usize>,
    pub(crate) total_files: usize,
}

impl DirTree {
    pub fn new(compact_threshold: Option<usize>) -> Self {
        Self {
            root: DirNode::new_directory("/".to_string()),
            compact_threshold,
            total_files: 0,
        }
    }

    pub fn insert_file(&mut self, path: &Path, inode: InodeKey, stats: InodeIOStats) {
        let mut current = &mut self.root;
        // Skip the root directory, its implied by the root of the tree
        let mut components = path.components().into_iter().skip(1).peekable();
        while let Some(component) = components.next() {
            let name = component.as_os_str().to_str().unwrap().to_string();
            let dir_stats = current.mut_stats();
            dir_stats.read_bytes += stats.read_bytes;
            dir_stats.written_bytes += stats.written_bytes;

            if components.peek().is_some() {
                if let DirNode::Directory { children, .. } = current {
                    current = children
                        .entry(name.clone())
                        .or_insert_with(|| DirNode::new_directory(name));
                }
            } else {
                if let DirNode::Directory {
                    children,
                    is_compacted,
                    ..
                } = current
                {
                    if !*is_compacted {
                        children
                            .entry(name.clone())
                            .and_modify(|node| {
                                if let DirNode::File {
                                    stats: file_stats, ..
                                } = node
                                {
                                    file_stats.read_bytes += stats.read_bytes;
                                    file_stats.written_bytes += stats.written_bytes;
                                }
                            })
                            .or_insert_with(|| {
                                self.total_files += 1;
                                if stats.read_bytes > 0 {
                                    log::trace!(
                                        "First read detected: {:?} (read_bytes={})",
                                        path,
                                        stats.read_bytes
                                    );
                                }
                                if stats.written_bytes > 0 {
                                    log::trace!(
                                        "First write detected: {:?} (written_bytes={})",
                                        path,
                                        stats.written_bytes
                                    );
                                }
                                DirNode::File { name, stats, inode }
                            });
                        if let Some(threshold) = self.compact_threshold {
                            if children.len() > threshold {
                                *is_compacted = true;
                                children.clear();
                            }
                        }
                    }
                }
            }
        }
    }

    pub fn cleanup(
        &mut self,
        inode_to_path: &HashMap<InodeKey, PathBuf>,
        inode_stats: &mut PerCpuHashMap<MapData, InodeKey, InodeIOStats>,
    ) -> CleanupStats {
        let mut stats = CleanupStats::default();
        let mut stack = vec![&mut self.root];

        while let Some(node) = stack.pop() {
            if let DirNode::Directory {
                children,
                is_compacted,
                ..
            } = node
            {
                if !*is_compacted {
                    let mut names_to_remove = Vec::new();

                    for (name, child) in children.iter() {
                        if let DirNode::File { inode, .. } = child {
                            if inode_to_path.get(inode).is_none() {
                                // No path found - mark for removal
                                names_to_remove.push((name.clone(), *inode));
                                stats.unresolved_removed += 1;
                            }
                        }
                    }

                    for (name, inode) in names_to_remove {
                        children.remove(&name);
                        let _ = inode_stats.remove(&inode);
                    }
                }

                for child in children.values_mut() {
                    if matches!(child, DirNode::Directory { .. }) {
                        stack.push(child);
                    }
                }
            }
        }

        self.total_files -= stats.unresolved_removed;
        stats
    }

    pub fn root(&self) -> &DirNode {
        &self.root
    }

    pub fn sync_and_cleanup(
        &mut self,
        inode_stats: &mut PerCpuHashMap<MapData, InodeKey, InodeIOStats>,
        inode_to_path: &HashMap<InodeKey, PathBuf>,
    ) -> Result<(usize, CleanupStats), Box<dyn std::error::Error>> {
        let mut entry_count = 0;

        for item in inode_stats.iter() {
            if let Ok((key, per_cpu_stats)) = item {
                entry_count += 1;
                if let Some(path) = inode_to_path.get(&key) {
                    let read_bytes_sum: u64 =
                        per_cpu_stats.iter().map(|stats| stats.read_bytes).sum();
                    let write_bytes_sum: u64 =
                        per_cpu_stats.iter().map(|stats| stats.written_bytes).sum();

                    let total_stats = InodeIOStats {
                        read_bytes: read_bytes_sum,
                        written_bytes: write_bytes_sum,
                    };
                    self.insert_file(path, key, total_stats);
                }
            }
        }
        let cleanup_stats = self.cleanup(inode_to_path, inode_stats);

        Ok((entry_count, cleanup_stats))
    }
}

#[derive(Default, Debug)]
pub struct CleanupStats {
    pub unresolved_removed: usize,
}
