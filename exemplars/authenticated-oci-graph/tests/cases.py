import copy, hashlib, json, random
E=hashlib.sha256(b"E").digest()
def rec(name,n,payload):
    raw=json.dumps([name,n[0],n[1],payload],ensure_ascii=False,separators=(",",":")).encode()
    return hashlib.sha256(b"R"+raw).digest()
def pri(s): return hashlib.sha256(s.encode()).digest(),s
def tm(t,k,r):
    if t is None:return (k,r,None,None,pri(k))
    if k==t[0]: return (k,r,t[2],t[3],t[4])
    if pri(k)<t[4]:
        a,b=split(t,k);return(k,r,a,b,pri(k))
    if k<t[0]:return(t[0],t[1],tm(t[2],k,r),t[3],t[4])
    return(t[0],t[1],t[2],tm(t[3],k,r),t[4])
def split(t,k):
    if t is None:return None,None
    if t[0]<k:
        a,b=split(t[3],k);return(t[0],t[1],t[2],a,t[4]),b
    a,b=split(t[2],k);return a,(t[0],t[1],b,t[3],t[4])
def th(t):
    if t is None:return E
    return hashlib.sha256(b"N"+th(t[2])+t[1]+th(t[3])).digest()

def slow(doc):
    ns={}; born={}
    def descendants(p):return[q for q in ns if q==p or q.startswith(p+"/")]
    def drop(p):
        for q in descendants(p):ns.pop(q,None);born.pop(q,None)
    def parents(p,b):
        cur=""
        for x in p.split("/")[:-1]:
            cur=x if not cur else cur+"/"+x
            if cur not in ns or ns[cur][0]!="dir":drop(cur);ns[cur]=["dir",493,None];born[cur]=b
    def layer(entries,ctx,base=None):
        for i,e in enumerate(entries):
            p,op=e["path"],e["op"]
            if op=="whiteout":drop(p);continue
            if op=="opaque":
                current={q for q in ns if born[q]==ctx and q.startswith(p+"/")};keep=set(current)
                for q in current:
                    while q.startswith(p+"/"):q=q.rpartition("/")[0];keep.add(q)
                for q in sorted([q for q in ns if q.startswith(p+"/") and q not in keep],reverse=True):drop(q)
                continue
            if op=="copytree":
                s=e["source"];snap=[(q,copy.deepcopy(ns[q]),born[q]) for q in ns if q==s or q.startswith(s+"/")]
                labels={}
                for q,n,_ in snap:
                    if n[0]=="file": labels[n[2][2]]=min(q[len(s):],labels.get(n[2][2],q[len(s):]))
                ranks={x:j for j,(x,_) in enumerate(sorted(labels.items(),key=lambda z:z[1]))}
                drop(p);parents(p,ctx)
                for q,n,_ in sorted(snap,key=lambda z:z[0].count("/")):
                    d=p+q[len(s):]
                    if n[0]=="file":n[2][2]=f"c:{ctx}:{i}:{ranks[n[2][2]]}"
                    ns[d]=n;born[d]=ctx
                continue
            parents(p,ctx);old=ns.get(p)
            if old and old[0]=="dir" and op!="dir":drop(p)
            if op=="dir":
                if old and old[0]!="dir":drop(p)
                ns[p]=["dir",e["mode"],None]
            elif op=="file":
                b=e["data"].encode();label=f"b:{base}:{i}" if base is not None else f"v:{ctx}:{i}"
                ns[p]=["file",e["mode"],[hashlib.sha256(b).hexdigest(),len(b),label]]
            elif op=="symlink":ns[p]=["symlink",e["mode"],e["target"]]
            else:
                t=ns[e["target"]];ns[p]=["file",t[1],t[2].copy()]
            born[p]=ctx
    def root_hash():
        cache={}
        def dh(path):
            tree=None
            children=[q for q in ns if q.rpartition("/")[0]==path]
            for q in children:
                name=q.rpartition("/")[2];n=ns[q]
                payload=dh(q).hex() if n[0]=="dir" else n[2]
                tree=tm(tree,name,rec(name,n,payload))
            return th(tree)
        return dh("").hex()
    for li,x in enumerate(doc["base_layers"]):layer(x,f"base-{li}",li)
    snaps={"base":(copy.deepcopy(ns),copy.deepcopy(born))}; answers={"base":None}
    order=[]
    for v in doc["versions"]:
        nonlocal_holder=snaps[v["parent"]];ns.clear();ns.update(copy.deepcopy(nonlocal_holder[0]));born.clear();born.update(copy.deepcopy(nonlocal_holder[1]))
        layer(v["entries"],v["id"]);snaps[v["id"]]=(copy.deepcopy(ns),copy.deepcopy(born))
    out=[]
    for vid in doc["requests"]:
        ns.clear();ns.update(snaps[vid][0]);born.clear();born.update(snaps[vid][1])
        out.append({"version":vid,"tree_sha256":root_hash(),"entries":len(ns),"file_bytes":sum(n[2][1] for n in ns.values() if n[0]=="file")})
    return{"answers":out}

def small_cases(sample):
    docs=[("sample",sample)]
    docs.append(("siblings",{"base_layers":[[{"path":"d/a","op":"file","mode":420,"data":"a"},{"path":"d/b","op":"file","mode":420,"data":"b"}]],"versions":[{"id":"x","parent":"base","entries":[{"path":"d/a","op":"whiteout"}]},{"id":"y","parent":"base","entries":[{"path":"d/c","op":"hardlink","target":"d/a"}]},{"id":"z","parent":"y","entries":[{"path":"q","op":"copytree","source":"d"},{"path":"q/a","op":"file","mode":384,"data":"A"}]}],"requests":["x","y","z","base","y"]}))
    docs.append(("opaque-overlap",{"base_layers":[[{"path":"a/x","op":"file","mode":420,"data":"x"},{"path":"a/q/y","op":"file","mode":384,"data":"y"}]],"versions":[{"id":"v","parent":"base","entries":[{"path":"a/q","op":"copytree","source":"a"},{"path":"a/new","op":"file","mode":420,"data":"n"},{"path":"a","op":"opaque"}]}],"requests":["v","base"]}))
    return[(n,d,slow(d)) for n,d in docs]

def wide_case(n=24000,m=24000):
    base=[{"path":f"w/f{i:05d}","op":"file","mode":420,"data":str(i)} for i in range(n)]
    vers=[{"id":f"s{i}","parent":"base","entries":[{"path":f"w/f{i:05d}","op":"file","mode":384,"data":"X"+str(i)}]} for i in range(m)]
    return{"base_layers":[base],"versions":vers,"requests":[f"s{i}" for i in range(m)]}

def wide_expected(n=24000,m=24000):
    def mk(k,r,l=None,rr=None):
        d=hashlib.sha256(b"N"+(E if l is None else l[5])+r+(E if rr is None else rr[5])).digest()
        return(k,r,l,rr,pri(k),d)
    def sp(t,k):
        if t is None:return None,None
        if t[0]<k:
            a,b=sp(t[3],k);return mk(t[0],t[1],t[2],a),b
        a,b=sp(t[2],k);return a,mk(t[0],t[1],b,t[3])
    def mg(a,b):
        if a is None:return b
        if b is None:return a
        if a[4]<b[4]:return mk(a[0],a[1],a[2],mg(a[3],b))
        return mk(b[0],b[1],mg(a,b[2]),b[3])
    def er(t,k):
        if t is None:return None
        if t[0]==k:return mg(t[2],t[3])
        if k<t[0]:return mk(t[0],t[1],er(t[2],k),t[3])
        return mk(t[0],t[1],t[2],er(t[3],k))
    def ins(t,k,r):
        a,b=sp(er(t,k),k);return mg(mg(a,mk(k,r)),b)
    tree=None; total=0
    for i in range(n):
        name=f"f{i:05d}";data=str(i).encode();total+=len(data)
        node=["file",420,[hashlib.sha256(data).hexdigest(),len(data),f"b:0:{i}"]]
        tree=ins(tree,name,rec(name,node,node[2]))
    out=[]
    for i in range(m):
        name=f"f{i:05d}";data=("X"+str(i)).encode()
        node=["file",384,[hashlib.sha256(data).hexdigest(),len(data),f"v:s{i}:0"]]
        changed=ins(tree,name,rec(name,node,node[2])); whash=changed[5].hex()
        dnode=["dir",493,None]; outer=hashlib.sha256(b"N"+E+rec("w",dnode,whash)+E).hexdigest()
        out.append({"version":f"s{i}","tree_sha256":outer,"entries":n+1,"file_bytes":total-len(str(i))+len(data)})
    return{"answers":out}

def chain_case(n=35000):
    versions=[]
    for i in range(n):
        versions.append({"id":f"c{i}","parent":"base" if i==0 else f"c{i-1}","entries":[{"path":"state","op":"file","mode":384+(i&1),"data":str(i)}]})
    return{"base_layers":[],"versions":versions,"requests":[f"c{i}" for i in range(n)]+["base","c0",f"c{n-1}"]}

def chain_expected(n=35000):
    out=[]
    for i in range(n):
        data=str(i).encode();node=["file",384+(i&1),[hashlib.sha256(data).hexdigest(),len(data),f"v:c{i}:0"]]
        digest=hashlib.sha256(b"N"+E+rec("state",node,node[2])+E).hexdigest()
        out.append({"version":f"c{i}","tree_sha256":digest,"entries":1,"file_bytes":len(data)})
    out.append({"version":"base","tree_sha256":E.hex(),"entries":0,"file_bytes":0})
    out.extend([out[0],out[n-1]])
    return{"answers":out}
