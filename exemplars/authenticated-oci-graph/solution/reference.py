#!/usr/bin/env python3
import hashlib, json, sys

EMPTY = hashlib.sha256(b"E").digest()

def hname(s): return hashlib.sha256(s.encode()).digest()
def dhex(b): return b.hex()

# node = (kind, mode, payload, born, digest, descendants, file_bytes)
# treap = (key, node, left, right, priority, digest, entries, file_bytes)
def directory(mode=493, tree=None, born=""):
    d = EMPTY if tree is None else tree[5]
    return ("dir", mode, tree, born, d, 0 if tree is None else tree[6], 0 if tree is None else tree[7])

def record(key, node):
    kind, mode, payload = node[:3]
    if kind == "dir": value = dhex(node[4])
    elif kind == "symlink": value = payload
    else: value = list(payload)
    raw = json.dumps([key,kind,mode,value],ensure_ascii=False,separators=(",",":")).encode()
    return hashlib.sha256(b"R"+raw).digest()

def make_t(key,node,left=None,right=None):
    ld=EMPTY if left is None else left[5]; rd=EMPTY if right is None else right[5]
    digest=hashlib.sha256(b"N"+ld+record(key,node)+rd).digest()
    entries=1+node[5]+(0 if left is None else left[6])+(0 if right is None else right[6])
    own=node[2][1] if node[0]=="file" else 0
    size=own+node[6]+(0 if left is None else left[7])+(0 if right is None else right[7])
    return (key,node,left,right,(hname(key),key),digest,entries,size)

def merge(a,b):
    if a is None: return b
    if b is None: return a
    if a[4] < b[4]: return make_t(a[0],a[1],a[2],merge(a[3],b))
    return make_t(b[0],b[1],merge(a,b[2]),b[3])

def split(t,key):
    if t is None: return None,None
    if t[0] < key:
        a,b=split(t[3],key); return make_t(t[0],t[1],t[2],a),b
    a,b=split(t[2],key); return a,make_t(t[0],t[1],b,t[3])

def erase(t,key):
    if t is None: return None
    if key==t[0]: return merge(t[2],t[3])
    if key<t[0]: return make_t(t[0],t[1],erase(t[2],key),t[3])
    return make_t(t[0],t[1],t[2],erase(t[3],key))

def put(t,key,node):
    t=erase(t,key); fresh=make_t(key,node)
    a,b=split(t,key); return merge(merge(a,fresh),b)

def get(t,key):
    while t is not None:
        if key==t[0]: return t[1]
        t=t[2] if key<t[0] else t[3]
    return None

def items(t):
    if t is not None:
        yield from items(t[2]); yield t[0],t[1]; yield from items(t[3])

def lookup(root,path):
    node=root
    for bit in path.split("/"):
        if node[0]!="dir": return None
        node=get(node[2],bit)
        if node is None: return None
    return node

def assign(root,path,value,born):
    parts=path.split("/")
    def rec(node,i):
        if node is None or node[0]!="dir": node=directory(493,None,born)
        tree=node[2]; key=parts[i]
        if i+1==len(parts):
            tree=erase(tree,key) if value is None else put(tree,key,value)
        else: tree=put(tree,key,rec(get(tree,key),i+1))
        return directory(node[1],tree,node[3])
    return rec(root,0)

def change_dir(root,path,mode,born):
    old=lookup(root,path)
    node=directory(mode,old[2] if old and old[0]=="dir" else None,born)
    return assign(root,path,node,born)

def filter_current(node,born):
    if node[0]!="dir": return node if node[3]==born else None
    tree=None
    for key,child in items(node[2]):
        kept=filter_current(child,born)
        if kept is not None: tree=put(tree,key,kept)
    if node[3]==born or tree is not None: return directory(node[1],tree,node[3])
    return None

def walk(node,prefix=""):
    yield prefix,node
    if node[0]=="dir":
        for key,child in items(node[2]):
            rel=key if not prefix else prefix+"/"+key
            yield from walk(child,rel)

def clone_tree(source,ctx,index,born):
    minima={}
    for rel,node in walk(source):
        if node[0]=="file": minima[node[2][2]]=min(rel,minima.get(node[2][2],rel))
    ranks={label:i for i,(label,_) in enumerate(sorted(minima.items(),key=lambda x:x[1]))}
    def clone(node):
        kind,mode,payload=node[:3]
        if kind=="file":
            sha,size,label=payload; label=f"c:{ctx}:{index}:{ranks[label]}"
            return (kind,mode,(sha,size,label),born,b"",0,0)
        if kind=="symlink": return (kind,mode,payload,born,b"",0,0)
        tree=None
        for key,child in items(payload): tree=put(tree,key,clone(child))
        return directory(mode,tree,born)
    return clone(source)

def apply_layer(root,entries,ctx,base_layer=None):
    born=ctx
    for i,e in enumerate(entries):
        p,op=e["path"],e["op"]
        if op=="whiteout": root=assign(root,p,None,born)
        elif op=="dir": root=change_dir(root,p,e["mode"],born)
        elif op=="file":
            data=e["data"].encode(); label=f"b:{base_layer}:{i}" if base_layer is not None else f"v:{ctx}:{i}"
            payload=(hashlib.sha256(data).hexdigest(),len(data),label)
            root=assign(root,p,("file",e["mode"],payload,born,b"",0,0),born)
        elif op=="symlink": root=assign(root,p,("symlink",e["mode"],e["target"],born,b"",0,0),born)
        elif op=="hardlink":
            target=lookup(root,e["target"])
            root=assign(root,p,("file",target[1],target[2],born,b"",0,0),born)
        elif op=="opaque":
            old=lookup(root,p); kept=filter_current(old,born)
            root=assign(root,p,directory(old[1],None if kept is None else kept[2],old[3]),born)
        else:
            source=lookup(root,e["source"]); copied=clone_tree(source,ctx,i,born)
            root=assign(root,p,copied,born)
    return root

def reconcile(doc):
    root=directory()
    for li,layer in enumerate(doc["base_layers"]): root=apply_layer(root,layer,f"base-{li}",li)
    versions={"base":root}
    for v in doc["versions"]: versions[v["id"]]=apply_layer(versions[v["parent"]],v["entries"],v["id"])
    answers=[]
    for vid in doc["requests"]:
        r=versions[vid]; answers.append({"version":vid,"tree_sha256":dhex(r[4]),"entries":r[5],"file_bytes":r[6]})
    return {"answers":answers}

def main():
    with open(sys.argv[1],encoding="utf-8") as f: doc=json.load(f)
    with open(sys.argv[2],"w",encoding="utf-8") as f: json.dump(reconcile(doc),f,ensure_ascii=False,separators=(",",":"))
if __name__=="__main__": main()
