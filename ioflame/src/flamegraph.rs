use crate::tracker::DirNode;
use inferno::flamegraph;
use std::path::PathBuf;

#[derive(Debug, Clone, Copy, clap::ValueEnum)]
pub enum OutputFormat {
    SVG,
    Folded,
}

fn create_folded_lines(root: &DirNode) -> (Vec<String>, Vec<String>) {
    let mut stack = vec![(root, PathBuf::new())];
    let mut read_output = Vec::new();
    let mut write_output = Vec::new();

    while let Some((node, path)) = stack.pop() {
        match node {
            DirNode::Directory {
                name,
                stats,
                children,
                is_compacted,
            } => {
                let current_path = path.join(name);

                if *is_compacted {
                    let folded_path = current_path
                        .components()
                        .map(|c| c.as_os_str().to_string_lossy())
                        .collect::<Vec<_>>()
                        .join(";");

                    if stats.read_bytes > 0 {
                        read_output
                            .push(format!("{};(many files) {}", folded_path, stats.read_bytes));
                    }
                    if stats.written_bytes > 0 {
                        write_output.push(format!(
                            "{};(many files) {}",
                            folded_path, stats.written_bytes
                        ));
                    }
                } else {
                    for child in children.values() {
                        stack.push((child, current_path.clone()));
                    }
                }
            }
            DirNode::File { name, stats, .. } => {
                let current_path = path.join(name);
                let folded_path = current_path
                    .components()
                    .map(|c| c.as_os_str().to_string_lossy())
                    .collect::<Vec<_>>()
                    .join(";");

                if stats.read_bytes > 0 {
                    read_output.push(format!("{} {}", folded_path, stats.read_bytes));
                }
                if stats.written_bytes > 0 {
                    write_output.push(format!("{} {}", folded_path, stats.written_bytes));
                }
            }
        }
    }
    (read_output, write_output)
}

fn create_flamegraph_svg(
    mut folded_lines: Vec<String>,
    output_path: &str,
    title: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    if folded_lines.is_empty() {
        return Ok(());
    }

    folded_lines.sort();

    let mut options = flamegraph::Options::default();
    options.title = title.to_string();
    options.count_name = "bytes".to_string();
    options.colors = flamegraph::color::Palette::Basic(flamegraph::color::BasicPalette::Hot);
    options.name_type = "Name:".to_string();
    options.image_width = Some(1200);
    let mut output_file = std::fs::File::create(output_path)?;
    flamegraph::from_lines(
        &mut options,
        folded_lines.iter().map(|s| s.as_str()),
        &mut output_file,
    )?;

    eprintln!(
        "Generated {} with {} entries",
        output_path,
        folded_lines.len()
    );
    Ok(())
}

pub fn generate_flamegraphs(
    root: &DirNode,
    format: OutputFormat,
    read_path: &str,
    write_path: &str,
) -> Result<(), Box<dyn std::error::Error>> {
    let (mut read_lines, mut write_lines) = create_folded_lines(root);

    match format {
        OutputFormat::SVG => {
            create_flamegraph_svg(read_lines, read_path, "File Read I/O - Bytes Read")?;
            create_flamegraph_svg(write_lines, write_path, "File Write I/O - Bytes Written")?;
        }
        OutputFormat::Folded => {
            if !read_lines.is_empty() {
                read_lines.sort();
                std::fs::write(read_path, read_lines.join("\n"))?;
            }
            if !write_lines.is_empty() {
                write_lines.sort();
                std::fs::write(write_path, write_lines.join("\n"))?;
            }
        }
    }

    Ok(())
}
