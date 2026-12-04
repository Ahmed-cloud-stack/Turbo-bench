# Repair the authenticated OCI image graph

Repair `/app/reconcile.py` and create `/app/output/sample.json` for `/app/sample.json`. Run `python3 /app/reconcile.py INPUT.json OUTPUT.json`.

The input contains `base_layers`, topologically ordered `versions`, and `requests`. Each base layer and each version's `entries` is processed in order. Version `base` is the result of all base layers. Every version has a unique `id`, a `parent` equal to `base` or an earlier id, and inherits its parent's complete snapshot before applying one layer. Sibling changes never leak.

Entries have a relative lexical POSIX `path` and `op`:

- `dir` has integer `mode`. It creates a directory or changes an existing directory's mode without removing children.
- `file` has integer `mode` and UTF-8 string `data`. It creates a new inode.
- `symlink` has integer `mode` and literal string `target`; targets are never followed.
- `hardlink` has `target`, which currently names a regular file. It creates another name for the same inode.
- `whiteout` removes the path and its subtree if present.
- `opaque` names a current directory. It removes descendants inherited from the parent snapshot while retaining entries created earlier in this version layer and their necessary directory ancestors.
- `copytree` has `source`, which currently names a directory. It snapshots that subtree before replacing `path`, so overlaps work. Files receive new inode labels, but internal hardlink classes remain linked. Distinct source classes are ranked by their smallest relative source path.

Missing parents are directories of mode 493. A non-directory parent is replaced by such a directory. A non-directory entry replaces a directory subtree. Paths are nonempty, at most 300 characters and 80 components, with no empty, `.` or `..` component or NUL. Total nodes visited by `opaque` and `copytree` sources are at most 30,000.

Inode labels are strings. A base file created at zero-based `(layer,entry)` is `b:L:E`. A version file is `v:ID:E`. A copied inode class of the entry at index `E` is `c:ID:E:R`, where `ID` is `base-L` for a base layer or the version id, and `R` is the zero-based rank above. Hardlinks retain labels.

Each directory authenticates its immediate children with a canonical Cartesian treap. A child's key is its name. Its priority is `(SHA256(name UTF-8).digest(), name)` in ascending lexicographic order; the smallest priority is the root. Define:

- empty digest: `SHA256(b"E")`
- payload: a directory's treap digest hex; a symlink target; or `[content_sha256,size,inode_label]` for a file
- compact record: UTF-8 `json.dumps([name,kind,mode,payload], ensure_ascii=False, separators=(",",":"))`
- record digest: `SHA256(b"R" + compact_record)`
- treap-node digest: `SHA256(b"N" + left_digest_bytes + record_digest_bytes + right_digest_bytes)`

Requests are version ids. Write `{"answers":[...]}` in input order. Each answer contains `version`, the root directory's `tree_sha256`, `entries` (all non-root names), and `file_bytes` (regular-file bytes counted once per surviving name, including hardlinks).

Limits: 80 base layers, 40,000 versions, 120,000 total entries, 120,000 requests, and 512 MiB/20 seconds per input. Edit only `/app/reconcile.py`. The repaired file may differ from the delivered one by at most 520 changed lines: the lines starting with `+` or `-` in `difflib.unified_diff(old_lines, new_lines, n=0)`, not counting the two file header lines. Standard library only.
