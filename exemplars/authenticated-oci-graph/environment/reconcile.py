#!/usr/bin/env python3
import hashlib, json, sys

def reconcile(doc):
    # BUG: this flat implementation mutates one snapshot and does not implement
    # canonical treaps, branching, opacity, copytree or inode labels.
    nodes = {}
    for layer in doc["base_layers"]:
        for e in layer:
            p, op = e["path"], e["op"]
            if op == "whiteout": nodes.pop(p, None)
            elif op == "file":
                b=e["data"].encode(); nodes[p]=("file",e["mode"],hashlib.sha256(b).hexdigest(),len(b))
            elif op == "dir": nodes[p]=("dir",e["mode"])
            elif op == "symlink": nodes[p]=("symlink",e["mode"],e["target"])
    return {"answers":[]}

def main():
    with open(sys.argv[1],encoding="utf-8") as f: doc=json.load(f)
    with open(sys.argv[2],"w",encoding="utf-8") as f: json.dump(reconcile(doc),f,separators=(",",":"))
if __name__ == "__main__": main()
